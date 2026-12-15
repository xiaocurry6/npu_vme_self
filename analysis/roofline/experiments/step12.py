"""Joint analytical screen. Factor the 36 link settings and four capacity bins."""
import argparse
import csv
import json
import os
from collections import Counter
from models.traffic import peak_window_rates
from itertools import product

import yaml
from experiments.common import ROOT, Run, fingerprint, read_csv
from experiments.step05 import select
from models import roofline as roof
from models.working_set import block_allocations

DIMS = "M_b N_b K_b TE".split()
FORMATS = {
    "FP16->FP32": (2, (1, 2)),
    "BF16->FP32": (2, (1, 2)),
    "INT8->INT32": (1, (1, 2, 4)),
    "FP32->FP32": (4, (1,)),
}
CAPS = [64, 128, 256, 512]
COPIES = ["222", "221", "111"]


def require(ok, why):
    if not ok:
        raise ValueError(why)


def inputs(folder):
    paths = []

    def load(base, step, names):
        mf = base / f"{step}_manifest.json"
        rec = json.loads(mf.read_text())
        require(rec["run_id"] == base.name and rec["checks"]["passed"], step)
        paths.append(mf)
        for name in ["config.yaml", *names]:
            p = base / f"{step}_{name}"
            require(fingerprint(p) == rec["artifact_sha256"][str(p.relative_to(ROOT))], p)
            paths.append(p)
        return yaml.safe_load((base / f"{step}_config.yaml").read_text())

    c = load(folder, "11", ["bandwidth.csv"])
    old = ROOT / "results" / c["base_run_id"]
    for step, names in [
        ("02", ["shapes.csv"]),
        ("03", ["buffers.csv", "events.csv"]),
        ("04", ["windows.csv"]),
    ]:
        load(old, step, names)
    cfg = load(old, "05", ["scan.csv"])
    rows = read_csv(folder / "11_bandwidth.csv")
    links = {}
    for x in rows:
        if x["control"] == "two":
            key = tuple(int(x[k]) for k in ("K", "D", "P_K"))
            links.setdefault(key, []).append(x)
    require(len(links) == 8 and all(len(v) == 36 for v in links.values()), "11 coverage")
    order = lambda r: tuple(
        int(r[k]) for k in ("vlsu_efficiency_pct", "dma_width_bit", "dma_efficiency_pct")
    )
    for group in links.values():
        group.sort(key=order)
    bands = [order(x) for x in next(iter(links.values()))]
    require(
        len(set(bands)) == 36 and all(list(map(order, v)) == bands for v in links.values()),
        "band order",
    )
    cfg.update(
        run_id=folder.name,
        base_run_id=old.name,
        layers=c["layers"],
        D=c["D"],
        P_K=c["P_K"],
        K_b=[32, 64, 128, 256],
        bands=bands,
        formats=FORMATS,
        copies=COPIES,
        capacity_KiB=CAPS,
    )
    cfg.pop("dma_B_per_cycle")
    cfg.pop("layer")
    oldrows = {}
    with (old / "05_scan.csv").open() as f:
        for x in csv.DictReader(f):
            if x["D"] in ("8", "16") and x["utilization_pct"] == "80" and x["dma_eff"] == "8":
                oldrows[tuple(x[k] for k in DIMS + ["strategy", "keep", "D", "P_K", "copies"])] = x

    def prior(name):
        with (old / name).open() as f:
            yield from csv.DictReader(f)

    (shape,) = [r for r in prior("02_shapes.csv") if r["config_id"] == "fp16_d8_p2"]
    require(int(shape["count"]) * int(shape["mac"]) == 1024**3, "02 shapes")
    sizes = {
        r["slot"]: int(r["slot_B"]) for r in prior("03_buffers.csv") if r["trace_id"] == "main"
    }
    require(sum(sizes.values()) == 65536, "03 slots")
    payload = sum(int(r["payload_B"]) for r in prior("03_events.csv") if r["trace_id"] == "main")
    traffic = Counter()
    for r in prior("04_windows.csv"):
        if r["window_set"] == "main_reuse":
            traffic[r["source"]] += int(r["length_B"])
    require(payload == traffic["DMA"] == traffic["Ara"] == 68 * 2**20, "03/04 bytes")
    return cfg, links, oldrows, paths


def geometry(cfg, K, dims, strategy, keep, size, copies):
    params = dict(cfg, layer=[1024, 1024, K])
    plan, a, q, epochs = roof.typed_block(params, dims, strategy, keep, size)
    ws = {c: block_allocations(plan, list(map(int, c)))[1] for c in copies}
    return params, plan, a, q, epochs, ws


def profile(g, d, pk):
    cfg, plan, a, q, epochs, ws = g
    p, _ = roof.demand(cfg, plan, q, d, pk, 80)
    t = plan.tile
    blocks = 1024**2 // (t.M * t.N)
    req = lambda k: p[k + "_B_per_cycle"]
    load, store = req("ara_load"), req("ara_store")
    return dict(
        blocks=blocks,
        epochs=epochs,
        register_bases="|".join(map(str, a["source_bases"])),
        resident_tiles=a["group_tiles"][0] * a["group_tiles"][1],
        block_budget80=p["block_budget_cycles"],
        peak=p["peak_mac_per_cycle"],
        **{k: v * blocks for k, v in q.items()},
        vrf_rw_B=round(p["block_mac"] / p["vrf_rw_mac_per_B"]) * blocks,
        array_input_B=round(p["block_mac"] / p["array_input_mac_per_B"]) * blocks,
        local_stage_B=p["local_stage_B"],
        dma_req=req("dma"),
        load_req=load,
        store_req=store,
        vlsu_req=round(load + store, 12),
        read_req=req("spm_read"),
        write_req=req("spm_write"),
        vrf_req=req("vrf_rw"),
        array_req=req("array_input"),
        shape_roof=p["shape_roof"],
        vrf_roof=p["vrf_rw_roof"],
        spm_roof=p["spm_total_roof"],
        array_roof=p["array_peak_B_per_cycle"] * p["array_input_mac_per_B"],
    )


def key(r):
    return (r["K"], r["D"], r["P_K"])


def details(r, b):
    target = r["peak"] * 0.8
    roofs = {k: r[k + "_roof"] for k in ("shape", "vrf", "spm", "array")}
    for name in ("dma", "vlsu"):
        roofs[name] = target * float(b[name + "_effective"]) / r[name + "_req"]
    rate = min(roofs.values())
    return dict(
        dma_roof=roofs["dma"],
        vlsu_roof=roofs["vlsu"],
        P_roof=rate,
        limit="|".join(k for k, v in roofs.items() if abs(v - rate) < 1e-9),
        reason="|".join(k for k, v in roofs.items() if v + 1e-9 < target),
        gap_MAC=max(0, round(target - rate, 10)),
    )


def scan(cfg, links, oldrows):
    records = []
    for layer in cfg["layers"]:
        K = layer[2]
        for m, n, k, te, (s, keep) in product(*(cfg[x] for x in DIMS), cfg["strategies"]):
            dims = (m, n, k, te)
            invalid = s == "A" and ((m + te - 1) // te) * ((n + te - 1) // te) > 4
            if not invalid:
                g = geometry(cfg, K, dims, s, keep, 2, COPIES)
            for d, pk in product(cfg["D"], cfg["P_K"]):
                bands = links[K, d, pk]
                p = {}
                if not invalid:
                    p = profile(g, d, pk)
                    points = [details(p, b) for b in bands]
                    for field, subset in [("dma_roof", points[:12]), ("vlsu_roof", points[::12])]:
                        p[field + "_vector"] = "|".join(format(x[field], ".12g") for x in subset)
                    for u in (80, 100):
                        p[f"pass{u}_mask"] = format(
                            sum(
                                1 << i
                                for i, x in enumerate(points)
                                if x["P_roof"] + 1e-9 >= p["peak"] * u / 100
                            ),
                            "09x",
                        )
                    for name in ("dma", "vlsu"):
                        p[name + "_fail80"] = format(
                            sum(1 << i for i, x in enumerate(points) if name in x["reason"]), "09x"
                        )
                parent = f"t{len(records):05}"
                for copies in COPIES:
                    old = (
                        oldrows[tuple(map(str, (*dims, s, keep, d, pk, copies)))]
                        if K == 1024
                        else None
                    )
                    r = dict(
                        run_id=cfg["run_id"],
                        case_id=f"t{len(records):05}",
                        parent_case_id=parent if copies != "222" else "",
                        base_run_id=cfg["base_run_id"],
                        base_case_id=old["case_id"] if old else bands[0]["base_case_id"],
                        link_group=bands[0]["case_id"],
                        scope="layer",
                        precision=cfg["precision"],
                        M=1024,
                        N=1024,
                        K=K,
                        D=d,
                        P_K=pk,
                        M_b=m,
                        N_b=n,
                        K_b=k,
                        TE=te,
                        matrix_tile_B=16 * te**2,
                        strategy=s,
                        keep=keep,
                        order="MN",
                        copies=copies,
                        **p,
                    )
                    if not invalid:
                        r.update(g[-1][copies])
                        if old:
                            require(
                                int(old["spm_reserved_B"]) == r["spm_reserved_B"]
                                and abs(float(old["dma_B_per_cycle"]) - r["dma_req"]) < 1e-9,
                                old["case_id"],
                            )
                    r["min_bin_KiB"] = next(
                        (cap for cap in CAPS if not invalid and r["spm_reserved_B"] <= cap * 1024),
                        0,
                    )
                    r["reason"] = (
                        "residency"
                        if invalid
                        else "capacity"
                        if not r["min_bin_KiB"]
                        else "bandwidth"
                        if not int(r["pass80_mask"], 16)
                        else ""
                    )
                    records.append(r)
    return records


def choose(records, links):
    best = {}
    chosen = {}

    def add(r, i, cap, why):
        chosen.setdefault((r["case_id"], i, cap), set()).add(why)

    for r in records:
        if r["copies"] != "222" or not r["min_bin_KiB"]:
            continue
        group = key(r)
        size = r["spm_reserved_B"]
        need = r["dma_req"]
        tie = (r["read_req"] + r["write_req"], r["TE"], r["case_id"])
        for i, b in enumerate(links[group]):
            if int(r["pass80_mask"], 16) >> i & 1:
                select(best, (group, i, 0, "min_capacity"), (size, need, *tie), r)
                for cap in CAPS:
                    if size <= cap * 1024:
                        select(best, (group, i, cap, "min_dma"), (need, size, *tie), r)
            else:
                gap = details(r, b)["gap_MAC"]
                for cap in CAPS:
                    if size <= cap * 1024:
                        select(best, (group, i, cap, "closest_failure"), (gap, size, need, *tie), r)
    for (_, i, cap, why), (_, r) in best.items():
        add(r, i, cap or r["min_bin_KiB"], why)
    for r in records:
        if r["copies"] != "222":
            continue
        if (r["M_b"], r["N_b"], r["TE"], r["strategy"]) == (64, 64, 32, "A") and r["K_b"] in (
            64,
            128,
        ):
            add(r, 24, 128, "fixed_block")
        if key(r) == (1024, 16, 2) and tuple(r[x] for x in DIMS) == (128, 128, 128, 32):
            add(r, 24, 256, "strategy_check")
    # At the fastest links also find bandwidth minima for alternative buffering,
    # even when the corresponding 222 geometry cannot fit.
    alternatives = {}
    for r in records:
        if r["copies"] == "222" or not r["min_bin_KiB"] or not int(r["pass80_mask"], 16) >> 35:
            continue
        for cap in CAPS:
            if r["min_bin_KiB"] <= cap:
                select(
                    alternatives,
                    (key(r), cap, r["copies"]),
                    (r["dma_req"], r["spm_reserved_B"], r["vlsu_req"], r["TE"]),
                    r,
                )
    byid = {r["case_id"]: r for r in records}
    for (_, cap, c), (_, r) in alternatives.items():
        add(byid[r["parent_case_id"]], 35, cap, "min_dma_" + c)
    return chosen


def shortlist(cfg, records, links, chosen):
    byid = {r["case_id"]: r for r in records}
    out = []
    cache = {}
    traces = {}
    seen = set()
    for (cid, i, cap), reasons in sorted(chosen.items()):
        ref = byid[cid]
        b = links[key(ref)][i]
        for precision, (size, pkset) in FORMATS.items():
            for pk in pkset if size != 2 else (ref["P_K"],):
                # Identical configurations from multiple FP16 parents share one recheck.
                for j, c in enumerate(COPIES):
                    orig = byid[f"t{int(cid[1:])+j:05}"]
                    dims = tuple(ref[k] for k in DIMS)
                    geom = (ref["K"], dims, ref["strategy"], ref["keep"], size)
                    ident = (geom, precision, ref["D"], pk, c, i, cap)
                    if ident in seen:
                        continue
                    seen.add(ident)
                    r = {
                        k: orig[k]
                        for k in (
                            "run_id",
                            "base_run_id",
                            "base_case_id",
                            "M",
                            "N",
                            "K",
                            "D",
                            *DIMS,
                            "strategy",
                            "keep",
                            "copies",
                            "matrix_tile_B",
                        )
                    }
                    r.update(
                        case_id=f"j{len(out):05}",
                        parent_case_id=orig["case_id"],
                        step11_case_id=b["case_id"],
                        precision=precision,
                        P_K=pk,
                        capacity_KiB=cap,
                        selection="|".join(sorted(reasons))
                        if precision == cfg["precision"]
                        else "precision_check",
                        role="precision_check"
                        if precision != cfg["precision"]
                        else "primary"
                        if c == "222"
                        else "buffer_control",
                        band=i,
                        **{
                            k: b[k]
                            for k in (
                                "dma_width_bit",
                                "dma_efficiency_pct",
                                "dma_effective",
                                "dma_request_B",
                                "vlsu_efficiency_pct",
                                "vlsu_effective",
                            )
                        },
                    )
                    if ref["reason"] == "residency":
                        r.update(reason="residency", trace_id="")
                    else:
                        if geom not in cache:
                            cache[geom] = geometry(cfg, *geom, COPIES)
                        g = cache[geom]
                        p = profile(g, ref["D"], pk)
                        r.update(p, **g[-1][c], **details(p, b))
                        if r["spm_reserved_B"] > cap * 1024:
                            r["reason"] = (r["reason"] + "|capacity").strip("|")
                        tid = traces.setdefault((geom, c), f"w{len(traces):04}")
                        r["trace_id"] = tid
                    out.append(r)
    windows = []
    periods = {}
    peaks = {}
    for (geom, c), tid in traces.items():
        _, plan, a, q, epochs, _ = cache[geom]
        events, period = roof.scheduled_requests(plan, a, tuple(map(int, c)))
        periods[tid] = period
        peaks[tid] = peak_window_rates(events)
        for action in ("dma_in", "dma_out", "ara_load", "ara_store"):
            require(
                sum(e["length_B"] for e in events if e["block_id"] == 0 and e["action"] == action)
                == q[action + "_B"],
                tid,
            )
        for num, e in enumerate(events):
            windows.append(
                dict(
                    run_id=cfg["run_id"],
                    trace_id=tid,
                    request_id=num,
                    period_ticks=period,
                    **{
                        k: e[k]
                        for k in (
                            "block_id",
                            "epoch",
                            "group_id",
                            "action",
                            "phase",
                            "allocation_id",
                            "slot",
                            "slot_B",
                            "live_from",
                            "live_until",
                            "start_tick",
                            "end_tick",
                            "offset_B",
                            "rows",
                            "row_B",
                            "row_stride_B",
                            "length_B",
                        )
                    },
                )
            )
    for r in out:
        if r["trace_id"]:
            r["cycles_per_tick80"] = r["block_budget80"] / periods[r["trace_id"]]
            for name, source in (("dma", "DMA"), ("vlsu", "Ara"), ("spm", "SPM")):
                r[name + "_window_peak"] = peaks[r["trace_id"]][source] / r["cycles_per_tick80"]
            r["window_risk"] = "|".join(
                k
                for k in ("dma", "vlsu")
                if r[k + "_window_peak"] > float(r[k + "_effective"]) + 1e-9
            )
    return out, windows


def export(path, rows):
    fields = dict.fromkeys(k for row in rows for k in row)
    with path.open("x", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def validate(rs, out, windows, links):
    require(len(rs) == len({r["case_id"] for r in rs}) == 18432, "grid")
    counts = Counter()
    for r in rs:
        fits = sum(0 < r["min_bin_KiB"] <= c for c in CAPS)
        for u in [80, 100]:
            counts[str(u)] += fits * int(r.get(f"pass{u}_mask", "0"), 16).bit_count()
        if r["reason"] == "residency":
            continue
        require(r["spm_total_B"] == r["dma_B"] + r["ara_load_B"] + r["ara_store_B"], r["case_id"])
        if r["strategy"] == "A" and (r["M_b"], r["N_b"], r["K_b"], r["TE"], r["copies"]) == (
            64,
            64,
            128,
            32,
            "222",
        ):
            for i, b in enumerate(links[key(r)]):
                for u in (80, 100):
                    require(
                        (int(r[f"pass{u}_mask"], 16) >> i & 1) == (b[f"pass_bound{u}"] == "True"),
                        b["case_id"],
                    )
    (ref,) = [r for r in rs if r["base_case_id"] == "s063056"]
    require(
        (ref["spm_reserved_B"], ref["load_req"], ref["store_req"]) == (98304, 6.4, 0.4), "s063056"
    )
    require(
        {r["trace_id"] for r in out if r["trace_id"]} == {e["trace_id"] for e in windows}, "windows"
    )
    require(
        all(
            e["live_from"] <= e["start_tick"] < e["end_tick"] <= e["live_until"]
            and e["offset_B"] + (e["rows"] - 1) * e["row_stride_B"] + e["row_B"] <= e["slot_B"]
            for e in windows
        ),
        "lifetimes",
    )
    byid = {x["case_id"]: x for x in rs}
    require(len(out) == len({r["case_id"] for r in out}), "duplicate selection")
    for x in out:
        base = byid[x["parent_case_id"]]
        if x["role"] != "precision_check":
            feasible = 0 < base["min_bin_KiB"] <= x["capacity_KiB"] and bool(
                int(base["pass80_mask"], 16) >> x["band"] & 1
            )
            require(feasible == (not x["reason"]), x["case_id"])
    total = len(rs) * 36 * 4
    return dict(
        planned=total,
        actual=total,
        passed80=counts["80"],
        failed80=total - counts["80"],
        passed100=counts["100"],
        uncovered=0,
        scan_rows=len(rs),
        shortlist_rows=len(out),
        precision_checks=sum(r["role"] == "precision_check" for r in out),
        windows=len(windows),
    )


def main():
    from experiments.step12_report import publish

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    folder = ROOT / "results" / args.run_id
    cfg, links, old, paths = inputs(folder)
    run = Run(args.run_id, "12")
    paths.extend(
        ROOT / k
        for k in (
            "../../plan/GEMM_Roofline分析计划.md",
            "experiments/step12.py",
            "experiments/step12_report.py",
            "experiments/common.py",
            "experiments/plots.py",
            "experiments/step05.py",
            "tests/test_step12.py",
            "models/tiling.py",
            "models/working_set.py",
            "models/traffic.py",
            "models/roofline.py",
            "models/array.py",
            "models/dma.py",
            "models/feed.py",
        )
    )
    (folder / "12_config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step12.py")
    if run.record["tests"]["exit_code"]:
        run.finish(paths, passed=False)
        raise SystemExit(1)
    rs = scan(cfg, links, old)
    out, windows = shortlist(cfg, rs, links, choose(rs, links))
    checks = validate(rs, out, windows, links)
    for name, rows in [("scan", rs), ("shortlist", out), ("windows", windows)]:
        export(folder / f"12_{name}.csv", rows)
    publish(run, rs, links, checks)
    run.finish(paths, passed=True, **checks)
    print(checks)


if __name__ == "__main__":
    main()
