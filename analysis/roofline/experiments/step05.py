"""Step 05. Batch the FP16 analytical sweep by tiling and traversal."""
import argparse
import csv
import json
import os
from pathlib import Path
from itertools import product
from collections import Counter
from contextlib import ExitStack
from math import ceil, prod
import yaml

from experiments.common import ROOT, Run, read_csv, write_csv, fingerprint
from models import roofline as roof
from models.traffic import maxima

CONFIG = ROOT / "configs/sweep.yaml"
INPUTS = {
    "01": ["reference"],
    "02": ["array", "shapes"],
    "03": ["dma", "buffers"],
    "04": ["traffic", "intervals"],
}


def inputs(folder, path):
    cfg = yaml.safe_load(path.read_text())
    sources = [path]
    raw = {}
    manifests = {}
    for step, names in INPUTS.items():
        mf = folder / f"{step}_manifest.json"
        rec = json.loads(mf.read_text())
        if (rec["run_id"], rec["step"], rec["checks"]["passed"]) != (folder.name, step, True):
            raise ValueError(f"invalid step {step} handover")
        manifests[step] = rec
        sources.append(mf)
        for name in ["config", *names]:
            file = folder / f"{step}_{name}.{'yaml' if name=='config' else 'csv'}"
            key = f"results/{folder.name}/{file.name}"
            if fingerprint(file) != rec["artifact_sha256"][key]:
                raise ValueError(f"changed {file}")
            sources.append(file)
            if name == "config":
                raw[step] = yaml.safe_load(file.read_text())
            else:
                raw[name] = read_csv(file)
    for rec in manifests.values():
        for source in sources[1:]:
            key = f"results/{folder.name}/{source.name}"
            if key in rec["input_sha256"] and fingerprint(source) != rec["input_sha256"][key]:
                raise ValueError(f"inconsistent handover {source}")
    prev = raw["04"]["upstream"]
    if (
        cfg["layer"] != [prev["layer"][x] for x in "MNK"]
        or cfg["precision"] != raw["03"]["precision"]
        or any(cfg[k] != prev["main"][k] for k in ("D", "P_K", "utilization_pct"))
        or cfg["assumptions"]["spm_mode"] != "reuse"
        or cfg["assumptions"]["vrf_mode"] != "local"
        or cfg["assumptions"]["extra_B"] != 0
    ):
        raise ValueError("expected step 03 FP16 main sweep and step 04 reuse/local")
    cfg.update(
        run_id=folder.name,
        rtl=raw["04"]["rtl"],
        windows=raw["04"]["assumptions"],
        layout=prev["layout"],
        units=prev["units"],
        to_calibrate=raw["04"]["to_calibrate"],
    )
    return cfg, raw, sources


def regression(cfg, raw):
    rows = []

    def check(step, cid, metric, val, ref):
        rows.append(
            dict(
                run_id=cfg["run_id"],
                step=step,
                parent_case_id=cid,
                metric=metric,
                actual=val,
                expected=ref,
                delta=float(val) - float(ref),
            )
        )

    cache = {}
    for r in raw["reference"]:
        cid = r["case_id"]
        if cid not in cache:
            sub = dict(cfg, layer=[int(r[k]) for k in ("M_b", "N_b", "K")])
            p, a = roof.setup(
                sub, *[int(r[k]) for k in ("M_b", "N_b", "K_b", "TE")], r["strategy"], "none"
            )
            q, ws, _ = roof.block(p, a, [[2, 2, 2]], "reload" if cid == "reload" else "reuse")
            metrics, _ = roof.demand(sub, p, q, 8, int(r["P_K"]), 80)
            cache[cid] = dict(
                **q,
                **metrics,
                spm_reserved_B=ws[2, 2, 2]["spm_reserved_B"],
                budget_cycles=metrics["block_budget_cycles"],
                mac=metrics["block_mac"],
                segments=p.tile.K // p.tile.K_b,
            )
        check("01", cid, r["metric"], cache[cid][r["metric"]], r["hand"])
    p, a = roof.setup(cfg, *raw["03"]["block"], 32, "A", "none")
    q, ws, _ = roof.block(p, a, [[2, 2, 2]])
    mult = prod(cfg["layer"]) // (p.tile.M * p.tile.N * p.tile.K)
    upper = {r["case_id"]: r for r in raw["array"]}
    prev = {
        r["step03_case_id"]: r
        for r in raw["traffic"]
        if r["spm_mode"] == "reuse" and r["vrf_mode"] == "local"
    }
    spans, period, compute_share = roof.handover(p, a, [2, 2, 2], cfg)
    high = maxima(spans)
    for r in raw["dma"]:
        if r["scenario"] != "main":
            continue
        cid = r["case_id"]
        metrics, _ = roof.demand(cfg, p, q, *[int(r[k]) for k in ("D", "P_K", "utilization_pct")])
        base = upper[r["step02_case_id"]]
        for k, x in (
            ("budget_cycles", metrics["block_budget_cycles"] * mult),
            ("mac", metrics["block_mac"] * mult),
            ("ideal_cycles", metrics["block_ideal_cycles"] * mult),
        ):
            check("02", base["case_id"], k, x, base[k])
        for k, v in {
            **ws[2, 2, 2],
            **{key: q[key] * mult for key in ("dma_in_B", "dma_out_B", "dma_B")},
            "dma_B_per_cycle": metrics["dma_B_per_cycle"],
        }.items():
            check("03", cid, k, v, r[k])
        old = prev[cid]
        for name in ("read", "write", "total"):
            k = f"max_{name}_B_per_cycle"
            check(
                "04",
                old["case_id"],
                k,
                high[name + "_B_per_tick"] * period / metrics["block_budget_cycles"],
                old[k],
            )
        for k in (
            "spm_read_B_per_cycle",
            "spm_write_B_per_cycle",
            "vrf_read_B_per_cycle",
            "array_input_B_per_cycle",
            "ara_load_B_per_cycle",
            "ara_store_B_per_cycle",
        ):
            check("04", old["case_id"], k, metrics[k], old[k])
    return rows


def grid(cfg):
    return [
        cfg[k] if k != "K_b" else [cfg["layer"][2] if x == "full" else x for x in cfg[k]]
        for k in (
            "M_b",
            "N_b",
            "K_b",
            "TE",
            "strategies",
            "D",
            "P_K",
            "utilization_pct",
            "copies",
            "dma_B_per_cycle",
        )
    ]


def batches(cfg):
    M, N, K = cfg["layer"]
    axes = grid(cfg)
    for m, n, k, te, (strategy, keep) in product(*axes[:5]):
        valid = strategy != "A" or ceil(m / te) * ceil(n / te) <= 4
        if valid:
            plan, a = roof.setup(cfg, m, n, k, te, strategy, keep)
            q, ws, epochs = roof.block(plan, a, cfg["copies"])
        for d, pk, u in product(*axes[5:8]):
            common = dict(
                run_id=cfg["run_id"],
                M=M,
                N=N,
                K=K,
                precision=cfg["precision"],
                M_b=m,
                N_b=n,
                K_b=k,
                TE=te,
                strategy=strategy,
                keep=keep,
                order="MN",
                D=d,
                P_K=pk,
                utilization_pct=u,
            )
            if valid:
                metrics, reasons = roof.demand(cfg, plan, q, d, pk, u)
                count = M * N // (m * n)
                full = dict(
                    scope="layer",
                    blocks=count,
                    epochs_per_block=epochs,
                    mac=M * N * K,
                    budget_cycles=count * metrics["block_budget_cycles"],
                    **metrics,
                    **{key: x * count for key, x in q.items()},
                )
                yield common, full, reasons, ws
            else:
                yield common, {}, ["residency"], {}


def select(best, key, score, row):
    if key not in best or score < best[key][0]:
        best[key] = (score, row)


def consider(best, r, cfg):
    """Find extrema before rounding to hardware bins, and exact boundary controls."""
    d, pk, u = (r[x] for x in ("D", "P_K", "utilization_pct"))
    base = (d, pk, u)
    reason = r["reason"]
    if reason == "residency":
        return
    size = r["spm_reserved_B"]
    need = r["dma_B_per_cycle"]
    bw = r["dma_eff"]
    copies = r["copies"]
    caps = cfg["capacity_KiB"]
    rates = cfg["dma_B_per_cycle"]
    # At equal minima prefer less SPM traffic, less tile storage, then stable grid ID.
    tie = (r["spm_total_B_per_cycle"], r["TE"], r["case_id"])
    for group in ["any", copies] if copies != "111" else ["any"]:
        if not reason or reason == "capacity":
            select(best, (*base, group, "min_capacity", bw), (size, need, *tie), r)
        # Continuous DMA requirement remains visible even outside the grid.
        if reason in ("", "dma") and bw == next((v for v in rates if v >= need), rates[-1]):
            for cap in caps:
                if size <= cap * 1024:
                    select(best, (*base, group, "min_dma", cap), (need, size, *tie), r)
    if copies == "222" and not reason:
        if size in {v * 1024 for v in caps}:
            select(best, (*base, "222", "capacity_edge", size // 1024), (bw, need, *tie), r)
        select(best, (*base, "222", "dma_edge", bw), (bw - need, size, *tie), r)
    if copies == "222" and reason and "|" not in reason:
        gap = {
            "capacity": size - caps[-1] * 1024,
            "dma": need - bw,
            "ara_load": r["ara_load_B_per_cycle"] - 16,
            "ara_store": r["ara_store_B_per_cycle"] - 16,
        }.get(reason, 0)
        select(best, (*base, "222", "reject_" + reason, 0), (gap, size, bw, *tie), r)
    if (
        (d, pk, u, bw, copies) == (8, 2, 80, 8, "222")
        and r["TE"] == 32
        and r["strategy"] == "A"
        and r["M_b"] == r["N_b"] == 64
    ):
        select(best, (*base, "222", "K_control", r["K_b"]), tie, r)
    if (
        (d, pk, u, bw, copies) == (8, 2, 80, 8, "222")
        and r["TE"] == 32
        and ((r["M_b"], r["N_b"], r["K_b"]) in ((128, 128, 64), (64, 64, 64)))
    ):
        select(best, (*base, "222", "control_" + r["strategy"] + "_" + r["keep"], r["M_b"]), tie, r)


def shortlist(best, cfg):
    choices = []
    windows = []
    cache = {}
    for (d, pk, u, group, kind, fixed), (_, r) in sorted(best.items()):
        cid = r["case_id"]
        if cid not in cache:
            p, a = roof.setup(cfg, *[r[k] for k in ("M_b", "N_b", "K_b", "TE", "strategy", "keep")])
            copies = tuple(map(int, r["copies"]))
            spans, period, compute_share = roof.handover(p, a, copies, cfg)
            scale = r["block_budget_cycles"] / period
            high = maxima(spans)
            for i, x in enumerate(spans):
                windows.append(
                    dict(
                        run_id=cfg["run_id"],
                        case_id=cid,
                        interval_id=i,
                        scope="three_blocks" if copies[2] == 2 else "periodic_block",
                        ticks_per_block=period,
                        cycles_per_tick=scale,
                        **x,
                        **{
                            name + "_B_per_cycle": x[name + "_B_per_tick"] / scale
                            for name in (
                                "read",
                                "write",
                                "total",
                                "ara_load",
                                "ara_store",
                                "ara_rw",
                            )
                        },
                        dma_B_per_cycle=(x["dma_in_B_per_tick"] + x["dma_out_B_per_tick"]) / scale,
                    )
                )
            cache[cid] = {
                f"max_{key.replace('per_tick','per_cycle')}": val / scale
                if key.endswith("per_tick")
                else val
                for key, val in high.items()
            }
            # These are diagnostic deadlines, not additional average screening rules.
            active = compute_share
            cache[cid]["compute_budget_share"] = active
            cache[cid]["window_compute_exceeds"] = (
                r["target_mac_per_cycle"] > active * r["shape_roof"]
            )
            cache[cid]["max_dma_B_per_cycle"] = (
                max(x["dma_in_B_per_tick"] + x["dma_out_B_per_tick"] for x in spans) / scale
            )
        cap = (
            fixed
            if kind in ("min_dma", "capacity_edge")
            else r["first_fit_KiB"] or max(cfg["capacity_KiB"])
        )
        hi = cache[cid]
        choices.append(
            dict(
                selection_id=len(choices) + 1,
                kind=kind,
                fixed=fixed,
                subset=group,
                capacity_KiB=cap,
                **r,
                **hi,
                window_dma_exceeds=hi["max_dma_B_per_cycle"] > r["dma_eff"] + 1e-10,
                window_ara_exceeds=max(
                    hi["max_ara_load_B_per_cycle"], hi["max_ara_store_B_per_cycle"]
                )
                > 16 + 1e-10,
            )
        )
    return choices, windows


def bounds(cfg, choices):
    """Include empty intersections rather than silently dropping a hardware target."""
    rows = []
    lookup = {
        (r["D"], r["P_K"], r["utilization_pct"], r["subset"], r["kind"], r["fixed"]): r
        for r in choices
    }
    for d, pk, u, sub in product(
        cfg["D"], cfg["P_K"], cfg["utilization_pct"], ["any", "221", "222"]
    ):
        for kind, values in (
            ("min_capacity", cfg["dma_B_per_cycle"]),
            ("min_dma", cfg["capacity_KiB"]),
        ):
            for value in values:
                r = lookup.get((d, pk, u, sub, kind, value))
                rows.append(
                    dict(
                        run_id=cfg["run_id"],
                        D=d,
                        P_K=pk,
                        utilization_pct=u,
                        subset=sub,
                        kind=kind,
                        fixed=value,
                        status=(
                            "no_solution"
                            if not r
                            else "outside_grid"
                            if r["reason"]
                            else "analytical_only"
                        ),
                        case_id=r["case_id"] if r else "",
                        spm_KiB=r["spm_reserved_B"] / 1024 if r else "",
                        dma_B_per_cycle=r["dma_B_per_cycle"] if r else "",
                    )
                )
    return rows


def sweep(cfg, folder):
    axes = grid(cfg)
    strides = [prod(map(len, axes[i + 1 :])) for i in range(len(axes))]
    caps = cfg["capacity_KiB"]
    counts = Counter()
    best = {}
    n = 0
    profiles = 0
    with ExitStack() as files:
        streams = {
            k: files.enter_context((folder / f"05_{k}.csv").open("x", encoding="utf-8", newline=""))
            for k in ("scan", "profiles")
        }
        writers = {}

        def append(k, row):
            if k not in writers:
                writers[k] = csv.DictWriter(streams[k], fieldnames=row.keys(), lineterminator="\n")
                writers[k].writeheader()
            writers[k].writerow(row)

        for j, (common, metrics, reasons, ws) in enumerate(batches(cfg)):
            profile_id = f"p{j:05d}"
            if metrics:
                append("profiles", dict(profile_id=profile_id, **common, **metrics))
                profiles += 1
            for copies, bw in product(*axes[-2:]):
                parent = next(
                    (
                        n - (n // s % len(axis)) * s
                        for axis, s in reversed(list(zip(axes, strides)))
                        if n // s % len(axis)
                    ),
                    None,
                )
                if common["keep"] == "AB" and n % strides[4] == 0:
                    parent = n - strides[4]  # Only switch retention within strategy C.
                r = dict(
                    case_id=f"s{n:06d}",
                    parent_case_id="" if parent is None else f"s{parent:06d}",
                    profile_id=profile_id if metrics else "",
                    **common,
                    copies="".join(map(str, copies)),
                    dma_eff=bw,
                )
                n += 1
                if metrics:
                    size = ws[tuple(copies)]
                    roofs, failed = roof.screen(metrics, reasons, bw)
                    first = next((c for c in caps if c * 1024 >= size["spm_reserved_B"]), "")
                    if not first:
                        failed.append("capacity")
                    r.update(
                        **size,
                        first_fit_KiB=first,
                        **{
                            k: metrics[k]
                            for k in (
                                "target_mac_per_cycle",
                                "shape_roof",
                                "block_budget_cycles",
                                "dma_B_per_cycle",
                                "ara_load_B_per_cycle",
                                "ara_store_B_per_cycle",
                                "spm_read_B_per_cycle",
                                "spm_write_B_per_cycle",
                                "spm_total_B_per_cycle",
                                "vrf_rw_B_per_cycle",
                                "ara_serial_over_port",
                            )
                        },
                        **roofs,
                    )
                else:
                    failed = reasons
                r["reason"] = "|".join(failed)
                r["status"] = "reject" if failed else "analytical_only"
                for c in caps:
                    fit = bool(metrics and r["spm_reserved_B"] <= c * 1024)
                    r[f"pass_{c}"] = int(fit and not failed)
                    counts[f"pass_{c}"] += r[f"pass_{c}"]
                append("scan", r)
                counts[r["reason"] or "pass"] += 1
                consider(best, r, cfg)
    choices, windows = shortlist(best, cfg)
    frontier = bounds(cfg, choices)
    for key, rows in (("shortlist", choices), ("windows", windows), ("bounds", frontier)):
        write_csv(folder / f"05_{key}.csv", rows)
    return dict(
        scan=n,
        bounds=len(frontier),
        profiles=profiles,
        shortlist=len(choices),
        windows=len(windows),
        capacity_checks=n * len(caps),
        counts=dict(counts),
    )


def main():
    from experiments.step05_report import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    run = Run(args.run_id, "05")
    cfg, raw, sources = inputs(run.results, args.config.resolve())
    (run.results / "05_config.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True)
    )
    reg = regression(cfg, raw)
    write_csv(run.results / "05_regression.csv", reg)
    stats = sweep(cfg, run.results)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step05.py")
    passed = run.record["tests"]["exit_code"] == 0 and all(r["delta"] == 0 for r in reg)
    render(run, cfg, stats, passed)
    sources.extend(
        ROOT / p
        for p in (
            "models/array.py",
            "models/tiling.py",
            "models/dma.py",
            "models/working_set.py",
            "models/traffic.py",
            "models/feed.py",
            "models/roofline.py",
            "experiments/common.py",
            "experiments/step05.py",
            "experiments/step05_report.py",
            "tests/test_step05.py",
            "pyproject.toml",
            "../../plan/GEMM_Roofline分析计划.md",
            "../../note/Zvt矩阵扩展_spec阅读笔记.md",
        )
    )
    run.finish(sources, passed=passed, regressions=len(reg), **stats)
    print(run.manifest, run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
