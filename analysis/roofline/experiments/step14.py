"""Controlled step 14 topology comparisons, using the step 13 physical request sources."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
from itertools import product
import yaml
from experiments.common import ROOT, Run, fingerprint, read_csv, write_csv
from models.layout import candidate_slots
from models.sram import shared_organization
from simulator.engine import simulate, fabric_run
from simulator.metrics import fabric_metrics

CONFIG = ROOT / "configs/interconnect.yaml"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inputs(folder):
    cfg = yaml.safe_load(CONFIG.read_text())
    require(folder.name == cfg["run_id"], "wrong run")
    mf = folder / "13_manifest.json"
    rec = json.loads(mf.read_text())
    require(rec["checks"]["passed"] and rec["run_id"] == folder.name, "13 checks")
    paths = [
        CONFIG,
        mf,
        ROOT / "../../plan/GEMM_Roofline分析计划.md",
        ROOT / "../../plan/NPU_DMA设计要点.md",
    ]
    for name in ["13_config.yaml", "13_timing.csv", "13_layout.csv", "13_trace.csv"]:
        p = folder / name
        require(fingerprint(p) == rec["artifact_sha256"][str(p.relative_to(ROOT))], p)
        paths.append(p)
    for file, module in [("ara_system.sv", "i_system_mux"), ("ara_soc.sv", "i_soc_xbar")]:
        rtl = Path(cfg["ara_src"]) / file
        require(module in rtl.read_text(), module)
        paths.append(rtl)
    prior = yaml.safe_load((folder / "13_config.yaml").read_text())
    layouts = {r["case_id"]: r for r in read_csv(folder / "13_layout.csv")}
    refs = {}
    for r in read_csv(folder / "13_timing.csv"):
        if r["case_id"] not in [cfg["reference"], cfg["failure"]]:
            continue
        l = layouts[r["layout_id"]]
        require(
            l["status"] == "fit"
            and r["status"] == "simulated"
            and r["base_run_id"] == cfg["base_run_id"],
            r["case_id"],
        )
        r.update(KMAX=2, spm_reserved_B=l["logical_B"])
        org = shared_organization(int(r["capacity_KiB"]), int(r["banks"]), int(r["word_bits"]))
        slots, banks = candidate_slots(r, org, r["policy"], r["variant"])
        require("|".join(str(x["high_water_B"]) for x in banks) == l["high_water_B"], "placement")
        refs[r["case_id"]] = (r, slots)
    require(len(refs) == 2 and refs[cfg["failure"]][0]["target_met"] == "False", "controls")
    require(
        any(r["case_id"] == cfg["reference"] for r in read_csv(folder / "13_trace.csv")), "trace"
    )
    cfg["assumptions"] = prior["assumptions"]
    return cfg, refs, paths


def matrix(cfg):
    runs = []
    seen = {}

    def add(top, axis, scenario="gemm", ref=None, **changes):
        param = dict(cfg["defaults"], **changes)
        source = ref or cfg["reference"]
        key = (top, scenario, source, *param.values())
        if key in seen:
            return
        cid = f"x{len(runs):03}"
        seen[key] = cid
        runs.append(
            dict(
                case_id=cid,
                topology=top,
                axis=axis,
                scenario=scenario,
                step13_case_id=source,
                **param,
            )
        )

    for scenario in ("cpu", "dma", "gemm", "three"):
        for top in cfg["topologies"]:
            add(top, "directed", scenario, pressure=0 if scenario in ("dma", "gemm") else 25)
    for top in cfg["topologies"]:
        add(top, "matched")
        add(top, "equal128", dma=128, ddr=128)
        add(top, "equal512", dma=512, ddr=512)
        add(top, "failure", ref=cfg["failure"])
    for axis, values in cfg["scan"].items():
        for value in values:
            for top in cfg["topologies"]:
                add(top, axis, **{axis: value})
    for top in cfg["topologies"]:
        for policy, pressure in product(cfg["scan"]["policy"], cfg["scan"]["pressure"]):
            add(top, "policy_load", policy=policy, pressure=pressure)
        for burst, depth in product(cfg["scan"]["burst"], (2, 8)):
            add(top, "burst_depth", "dma", pressure=0, burst=burst, outstanding=depth)
        for depth in (2, 8):
            add(top, "boundary", latency=100, pressure=50, outstanding=depth)
    base = {x["topology"]: x["case_id"] for x in runs if x["axis"] == "matched"}
    for x in runs:
        x["parent_case_id"] = (
            base[x["topology"]]
            if x["axis"] != "matched"
            else (base["T1"] if x["topology"] != "T1" else "")
        )
    return runs


def bypass(cfg, row, slots):
    a = dict(
        cfg["assumptions"],
        dma_beat_B=int(row["dma_beat_B"]),
        dma_pct=100,
        vlsu_pct=100,
        word_B=int(row["word_bits"]) // 8,
    )
    layer = tuple(int(row[k]) for k in "MNK")
    s = simulate(slots, row, layer, dict(assumptions=a), "concurrent", False)[0]
    require(
        (s["cycles"], s["misses"], s["R"], s["W"])
        == tuple(int(row[k]) for k in ("cycles", "deadline_misses", "R", "W")),
        "step 13 mismatch",
    )
    return [s["cycles"], s["misses"]]


def execute(job):
    cfg, x, (r, slots) = job
    opts = dict(cfg, **x)
    trace = (
        x["axis"] in ("matched", "directed")
        and x["scenario"] in ("gemm", "three")
        and x["pressure"] > 0
    )
    s, h, log = fabric_run(opts, r, slots, x["scenario"], trace)
    metrics = fabric_metrics(s, h, r, x["scenario"], opts)
    require(
        s["dma_R_bytes"] == int(r["dma_in_B"]) and s["dma_W_bytes"] == int(r["dma_out_B"])
        if x["scenario"] == "gemm"
        else True,
        "directions",
    )
    tag = dict(
        run_id=cfg["run_id"], base_run_id=r["base_run_id"], base_case_id=r["base_case_id"], **x
    )
    common = dict(
        **tag,
        **{
            k: r[k]
            for k in "M N K D P_K M_b N_b K_b TE strategy copies precision capacity_KiB banks word_bits layout_id".split()
        },
        dma_in_B=s["dma_R_bytes"],
        dma_out_B=s["dma_W_bytes"],
        **metrics,
    )
    return common, [dict(run_id=cfg["run_id"], case_id=x["case_id"], **l) for l in log]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    cfg, refs, paths = inputs(ROOT / "results" / args.run_id)
    run = Run(args.run_id, "14")
    from experiments.step14_report import publish

    paths.extend(
        ROOT / k
        for k in (
            "experiments/common.py",
            "experiments/plots.py",
            "experiments/step14.py",
            "experiments/step14_report.py",
            "tests/test_step14.py",
            "models/interconnect.py",
            "models/sram.py",
            "models/layout.py",
            "models/array.py",
            "models/tiling.py",
            "simulator/arbitration.py",
            "simulator/axi.py",
            "simulator/engine.py",
            "simulator/metrics.py",
            "simulator/requests.py",
            "simulator/banks.py",
        )
    )
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step14.py")
    if run.record["tests"]["exit_code"]:
        run.finish(paths, passed=False)
        raise SystemExit(1)
    grid = matrix(cfg)
    controls = {k: bypass(cfg, *v) for k, v in refs.items()}
    print("bypass", controls, flush=True)
    rows = []
    logs = []
    jobs = [(cfg, x, refs[x["step13_case_id"]]) for x in grid]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for r, l in pool.map(execute, jobs):
            rows.append(r)
            logs.extend(l)
            if len(rows) % 24 == 0:
                print(len(rows), "/", len(grid), flush=True)
    policy = [
        r
        for r in rows
        if r["scenario"] == "gemm"
        and r["step13_case_id"] == cfg["reference"]
        and all(r[k] == v for k, v in cfg["defaults"].items() if k not in ("policy", "pressure"))
    ]
    require(
        len(rows) == len(grid) == len({r["case_id"] for r in rows}) and len(policy) == 36,
        "coverage",
    )
    for pct in cfg["scan"]["pressure"]:
        require(len({r["cpu_B"] for r in policy if r["pressure"] == pct}) == 1, "replay")
    gemm = [r for r in rows if r["scenario"] == "gemm"]
    checks = dict(
        planned=len(grid),
        actual=len(rows),
        uncovered=0,
        gemm=len(gemm),
        failed80=sum(r["utilization"] < 0.8 for r in gemm),
        replay_rows=len(policy),
        bypass=controls,
        trace_events=len(logs),
    )
    (run.results / "14_config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    write_csv(run.results / "14_topologies.csv", rows)
    fields = "run_id case_id parent_case_id step13_case_id topology policy pressure cpu_requests cpu_mean cpu_p95 cpu_p99 cpu_max cpu_max_wait dma_rate utilization deadline_misses max_late vlsu_wait bank_wait contested arb_max max_channel max_occupancy".split()
    write_csv(run.results / "14_arbitration.csv", [{k: r[k] for k in fields} for r in policy])
    write_csv(run.results / "14_trace.csv", logs)
    publish(run, rows, policy, checks)
    run.finish(paths, passed=True, **checks)
    print(checks)


if __name__ == "__main__":
    main()
