"""Paired cycle runs of independent 1RW SRAM banks with asymmetric request sources."""
import argparse
import csv
import json
import os
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import product
from pathlib import Path
import yaml
from experiments.common import ROOT, Run, fingerprint, read_csv
from models.sram import shared_organization
from models.layout import candidate_slots
from simulator.engine import simulate
from simulator.metrics import paired

CONFIG = ROOT / "configs/spm_parallel.yaml"


def require(ok, why):
    if not ok:
        raise ValueError(why)


def inputs(folder):
    paths = [CONFIG]
    cfg = yaml.safe_load(CONFIG.read_text())
    old = ROOT / "results" / cfg["base_run_id"]

    def verified(base, step, names):
        mf = base / f"{step}_manifest.json"
        paths.append(mf)
        m = json.loads(mf.read_text())
        require(m["run_id"] == base.name and m["checks"]["passed"], step)
        for suffix in ["config.yaml", *names]:
            path = base / f"{step}_{suffix}"
            require(m["artifact_sha256"][str(path.relative_to(ROOT))] == fingerprint(path), path)
            paths.append(path)
        return yaml.safe_load((base / f"{step}_config.yaml").read_text())

    c = verified(folder, "12", ["shortlist.csv", "windows.csv"])
    s = verified(old, "06", ["sram.csv"])
    layout = verified(old, "07", ["slots.csv", "layout.csv"])
    timing = verified(old, "08", ["timing.csv"])
    cfg.update(
        run_id=folder.name,
        assumptions=timing["assumptions"],
        trace=dict(cycles_per_stage=cfg["trace_cycles"]),
    )
    require(
        layout["assumptions"]["tensor_order"] == "ACB" and c["base_run_id"] == old.name, "layout"
    )

    def rows(base, name):
        with (base / name).open() as stream:
            yield from csv.DictReader(stream)

    layout_id = timing["cases"]["two"]
    org_id = next(
        x["step06_case_id"] for x in rows(old, "07_layout.csv") if x["case_id"] == layout_id
    )
    org = next(x for x in rows(old, "06_sram.csv") if x["case_id"] == org_id)
    require(
        org["port"] == "1RW"
        and int(org["peak_B_per_cycle"]) == 32
        and 2 in s["ports"]["1RW"]["banks"],
        org_id,
    )
    cfg["reference"] = {
        r["case_id"]: [int(r["cycles"]), int(r["deadline_misses"])]
        for r in rows(old, "08_timing.csv")
        if r["case_id"] in ("two_concurrent_banks", "two_concurrent_ideal")
    }
    selected = set(cfg["selected"]) | {cfg["control"], cfg["four"]}
    cases = {
        x["case_id"]: dict(x, KMAX=2, port="1RW")
        for x in rows(folder, "12_shortlist.csv")
        if x["case_id"] in selected
    }
    require(
        set(cases) == selected and all(r["precision"] == "FP16->FP32" for r in cases.values()),
        "selection",
    )
    slots, _ = candidate_slots(
        cases[cfg["control"]], shared_organization(128, 2, 128), "striped", "offset"
    )
    previous = [r for r in rows(old, "07_slots.csv") if r["case_id"] == layout_id]
    require(
        len(previous) == len(slots)
        and all(
            all(str(v) == r[k] for k, v in slots[r["slot"]].export().items()) for r in previous
        ),
        "07 slots",
    )
    volumes = defaultdict(Counter)
    for x in rows(folder, "12_windows.csv"):
        require(
            int(x["live_from"])
            <= int(x["start_tick"])
            < int(x["end_tick"])
            <= int(x["live_until"]),
            "lifetime",
        )
        if x["block_id"] == "0":
            volumes[x["trace_id"]][x["action"]] += int(x["length_B"])
    for r in cases.values():
        if r["trace_id"]:
            require(
                all(
                    volumes[r["trace_id"]][k] * int(r["blocks"]) == int(r[k + "_B"])
                    for k in ("ara_load", "ara_store", "dma_in", "dma_out")
                ),
                r["case_id"],
            )
    return cfg, cases, paths


def matrix(cfg, cases):
    """One full factorial control, plus matched physical peaks and targeted rate controls."""
    main = cfg["control"]
    for org, pol, var, width in product(
        cfg["organizations"], cfg["policies"], cfg["variants"], cfg["dma_beat_B"]
    ):
        yield main, org, pol, var, width, 100, 100, "width"
    yield main, [2, 128], "striped", "offset", 16, 50, 100, "compat"
    yield cfg["four"], [4, 128], "striped", "base", 16, 50, 100, "four"
    for cid in cfg["selected"]:
        r = cases[cid]
        if r["strategy"] != "A":
            yield cid, [4, 128], "striped", "base", 16, 100, 100, "analytical"
            continue
        # Per-array controls isolate geometry from source throttling.
        for org in cfg["organizations"] if cid in ("j14130", "j14125", "j30102") else [[4, 128]]:
            for w in (
                cfg["dma_beat_B"]
                if cid in ("j14130", "j14125", "j30102")
                else [int(r["dma_request_B"])]
            ):
                yield cid, org, "striped", "base", w, 100, 100, "candidate"
        if cid in cfg["fractional"]:
            yield cid, [4, 128], "striped", "base", int(r["dma_request_B"]), int(
                r["dma_efficiency_pct"]
            ), int(r["vlsu_efficiency_pct"]), "fractional"


def execute(job):
    idx, args, cfg, r = job
    cid, (n, w), policy, variant, width, de, ve, axis = args
    lid = f"{cid}_n{n}w{w}_{policy}_{variant}"
    tag = dict(
        run_id=cfg["run_id"],
        base_run_id=r["base_run_id"],
        base_case_id=r["base_case_id"],
        parent_case_id=cid,
        layout_id=lid,
        **{
            k: r[k]
            for k in (
                "M",
                "N",
                "K",
                "D",
                "P_K",
                "precision",
                "M_b",
                "N_b",
                "K_b",
                "TE",
                "strategy",
                "keep",
                "copies",
                "capacity_KiB",
                "trace_id",
                "selection",
            )
        },
        banks=n,
        word_bits=w,
        port="1RW",
        policy=policy,
        variant=variant,
    )
    org = shared_organization(int(r["capacity_KiB"]), n, w)
    layout = dict(**tag, case_id=lid, bank_B=org.bank_B, peak=org.peak)
    result = dict(
        **tag,
        case_id=f"p{idx:04}",
        axis=axis,
        scope="layer",
        dma_beat_B=width,
        dma_pct=de,
        vlsu_beat_B=16,
        vlsu_pct=ve,
        dma_available=width * de / 100,
        vlsu_available=16 * ve / 100,
        analytical_reason=r["reason"],
    )
    if r["strategy"] != "A" or not r["trace_id"]:
        layout.update(status="仅解析评估", reason=r["reason"] or "strategy")
        return layout, dict(result, status="仅解析评估"), [], []
    slots, banks = candidate_slots(r, org, policy, variant)
    layout.update(
        high_water_B="|".join(str(x["high_water_B"]) for x in banks),
        max_overflow_B=max(x["overflow_B"] for x in banks),
        pad_B=sum(x["padding_B"] for x in banks),
        gap_B=sum(x["gap_B"] for x in banks),
        logical_B=r["spm_reserved_B"],
    )
    if layout["max_overflow_B"]:
        layout.update(status="overflow", reason="bank_depth")
        return layout, dict(result, status="overflow"), [], []
    layout.update(status="fit", reason="")
    a = dict(cfg["assumptions"], dma_beat_B=width, word_B=org.word_B, dma_pct=de, vlsu_pct=ve)
    settings = dict(cfg, assumptions=a)
    layer = tuple(int(r[k]) for k in "MNK")
    trace = axis == "compat" or (
        axis == "width"
        and n == 4
        and w == 128
        and width == 32
        and variant == "base"
        and policy in ("striped", "pingpong")
    )

    def run(ideal):
        return simulate(slots, r, layer, settings, "concurrent", ideal, trace and not ideal)

    real, logs, line = run(False)
    ideal = run(True)[0]
    result.update(status="simulated", **paired(r, real, ideal))
    if axis == "compat":
        for st, name in [(real, "banks"), (ideal, "ideal")]:
            require(
                [st["cycles"], st["misses"]] == cfg["reference"]["two_concurrent_" + name], name
            )
    return (
        layout,
        result,
        [dict(run_id=cfg["run_id"], case_id=result["case_id"], **x) for x in logs],
        line,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    cfg, cases, paths = inputs(ROOT / "results" / args.run_id)
    run = Run(args.run_id, "13")
    jobs = [(i, x, cfg, cases[x[0]]) for i, x in enumerate(matrix(cfg, cases))]
    layouts = {}
    results = []
    traces = []
    lines = {}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for layout, res, log, line in pool.map(execute, jobs):
            require(layout == layouts.setdefault(layout["layout_id"], layout), "unstable placement")
            results.append(res)
            traces.extend(log)
            if line:
                lines[res["case_id"]] = line
            if len(results) % 40 == 0:
                print(len(results), "/", len(jobs), flush=True)
    from experiments.step13_report import publish

    paths.extend(
        ROOT / k
        for k in (
            "../../plan/GEMM_Roofline分析计划.md",
            "experiments/step13.py",
            "experiments/step13_report.py",
            "experiments/plots.py",
            "experiments/common.py",
            "tests/test_step13.py",
            "simulator/engine.py",
            "simulator/requests.py",
            "simulator/banks.py",
            "simulator/metrics.py",
            "models/layout.py",
            "models/sram.py",
            "models/tiling.py",
            "models/array.py",
        )
    )
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step13.py")
    if run.record["tests"]["exit_code"]:
        run.finish(paths, passed=False)
        raise SystemExit(1)
    (run.results / "13_config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    counts = Counter(r["status"] for r in results)
    real = [r for r in results if r["status"] == "simulated"]
    require(
        len(results) == len(jobs) == len({r["case_id"] for r in results}) and len(lines) == 3,
        "coverage",
    )
    require(
        all(r["issue"] <= r["grant"] < r["complete"] <= r["beat_complete"] for r in traces),
        "trace order",
    )
    checks = dict(
        planned=len(jobs),
        simulated=len(real),
        overflow=counts["overflow"],
        analytical_only=counts["仅解析评估"],
        unaccounted=len(jobs) - sum(counts.values()),
        met80=sum(x["target_met"] for x in real),
        all_deadlines=sum(x["deadline_misses"] == 0 for x in real),
        layouts=len(layouts),
        trace_words=len(traces),
    )
    for suffix, rows in [
        ("layout", list(layouts.values())),
        ("timing", results),
        ("trace", traces),
    ]:
        with (run.results / f"13_{suffix}.csv").open("x", newline="") as f:
            w = csv.DictWriter(
                f, fieldnames=dict.fromkeys(k for row in rows for k in row), lineterminator="\n"
            )
            w.writeheader()
            w.writerows(rows)
    publish(run, results, lines, checks)
    run.finish(paths, passed=True, **checks)
    print(checks)


if __name__ == "__main__":
    main()
