"""Step 08: bounded, cycle-level simulation on the selected resident-tile cases."""
import argparse, json, os, csv
from pathlib import Path
import yaml
from experiments.common import ROOT, Run, fingerprint, read_csv, write_csv
from models.layout import Slot
from simulator.engine import simulate
from simulator.metrics import summarize

CONFIG = ROOT / "configs/timing.yaml"


def inputs(folder, config):
    cfg = yaml.safe_load(config.read_text())
    sources = [config]
    data = {}
    for step, names in [
        ("04", ["config.yaml"]),
        ("05", ["config.yaml"]),
        ("06", ["config.yaml"]),
        ("07", ["config.yaml", "layout.csv", "slots.csv", "events.csv"]),
    ]:
        mf = folder / f"{step}_manifest.json"
        rec = json.loads(mf.read_text())
        assert rec["checks"]["passed"] and rec["run_id"] == folder.name and rec["step"] == step
        sources.append(mf)
        for name in names:
            f = folder / f"{step}_{name}"
            if fingerprint(f) != rec["artifact_sha256"][f"results/{folder.name}/{f.name}"]:
                raise ValueError(f)
            sources.append(f)
            if name.endswith("yaml"):
                data[step] = yaml.safe_load(f.read_text())
    a = cfg["assumptions"]
    if not (
        a["beat_B"] == a["ara_B_per_cycle"] == data["04"]["rtl"]["port_bit"] // 8 == 16
        and a["read_latency"] == data["06"]["assumptions"]["read_latency_cycles"] == 1
        and a["write_visibility"] == 1
        and data["06"]["assumptions"]["byte_write_enable"]
        and data["07"]["sweep"] == data["05"]
        and a["queue_words_per_flow"] >= 2
    ):
        raise ValueError("unexpected model configuration")
    cfg.update(run_id=folder.name, layer=data["05"]["layer"], precision=data["05"]["precision"])
    selected = set(cfg["cases"].values())
    rows = {x["case_id"]: x for x in read_csv(folder / "07_layout.csv") if x["case_id"] in selected}
    slots = {k: {} for k in selected}
    with (folder / "07_slots.csv").open() as f:
        for x in csv.DictReader(f):
            if x["case_id"] in selected:
                slots[x["case_id"]][x["slot"]] = Slot.from_record(x)
    events = read_csv(folder / "07_events.csv")
    for k, r in rows.items():
        if not (
            r["aligned"] == r["capacity_ok"] == "True"
            and r["strategy"] == "A"
            and (r["M_b"], r["N_b"], r["TE"], r["D"], r["P_K"], r["utilization_pct"])
            == ("64", "64", "32", "8", "2", "80")
            and int(r["dma_eff"]) == a["dma_B_per_cycle"]
            and r["precision"] == cfg["precision"]
        ):
            raise ValueError(k)
        for e in events:
            if e["trace_id"] == r["trace_id"]:
                s = slots[k][e["slot"]]
                assert s.row_B == int(e["row_stride_B"]) and s.rows >= int(e["rows"])
    return cfg, rows, slots, sources


def calculate(cfg, rows, slots):
    timing = []
    trace = []
    timeline = []
    for label, cid in cfg["cases"].items():
        r = rows[cid]
        layer = cfg["tail" if label == "tail" else "layer"]
        for mode in cfg["modes"]:
            for ideal in (True, False):
                detailed = (
                    label == cfg["trace"]["case"] and mode == cfg["trace"]["mode"] and not ideal
                )
                stats, logs, phases = simulate(slots[cid], r, layer, cfg, mode, ideal, detailed)
                if ideal:
                    base = stats
                name = f"{label}_{mode}"
                key = name + ("_ideal" if ideal else "_banks")
                timing.append(
                    dict(
                        run_id=cfg["run_id"],
                        case_id=key,
                        parent_case_id=("" if ideal else name + "_ideal"),
                        layout_id=cid,
                        label=label,
                        mode=mode,
                        no_conflict=ideal,
                        scope="layer",
                        M=layer[0],
                        N=layer[1],
                        K=layer[2],
                        **{
                            k: r[k]
                            for k in (
                                "precision",
                                "D",
                                "P_K",
                                "TE",
                                "strategy",
                                "M_b",
                                "N_b",
                                "K_b",
                                "copies",
                                "dma_eff",
                                "capacity_KiB",
                                "banks",
                                "word_bits",
                                "port",
                                "policy",
                                "suffix",
                            )
                        },
                        **summarize(stats, base, layer),
                    )
                )
                if detailed:
                    trace.extend(dict(run_id=cfg["run_id"], case_id=key, **x) for x in logs)
                    timeline = phases
        print(label, stats["cycles"], stats["conflicts"], flush=True)
    return timing, trace, timeline


def main():
    from experiments.step08_report import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    run = Run(args.run_id, "08")
    cfg, rows, slots, sources = inputs(run.results, args.config.resolve())
    timing, trace, timeline = calculate(cfg, rows, slots)
    (run.results / "08_config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    write_csv(run.results / "08_timing.csv", timing)
    write_csv(run.results / "08_trace.csv", trace)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step08.py")
    passed = run.record["tests"]["exit_code"] == 0
    render(run, timing, timeline, passed)
    sources.extend(
        ROOT / p
        for p in (
            "models/layout.py",
            "models/tiling.py",
            "models/array.py",
            "experiments/common.py",
            "experiments/step08.py",
            "experiments/step08_report.py",
            "tests/test_step08.py",
            "simulator/engine.py",
            "simulator/banks.py",
            "simulator/requests.py",
            "simulator/metrics.py",
            "pyproject.toml",
            "../../plan/GEMM_Roofline分析计划.md",
        )
    )
    run.finish(sources, passed=passed, timing=len(timing), trace=len(trace))
    print(run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
