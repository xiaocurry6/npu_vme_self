"""Step 04. Reuse validated traces to account for SPM, Ara, VRF and array payloads."""

import argparse
import json
import os
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from experiments.common import ROOT, Run, fingerprint, read_csv, write_csv
from models.feed import feed, pressure, register_groups, vector_counts
from models.tiling import Tiling
from models.traffic import intervals, maxima, rates, totals, windows

CONFIG = ROOT / "configs/ara.yaml"
ARA = Path("/home/robe/npu_vme/ara")
RTL_FILES = (
    "config/4_lanes.mk",
    "hardware/include/ara_pkg.sv",
    "hardware/src/ara_soc.sv",
    "hardware/tb/ara_tb_verilator.sv",
    "hardware/src/lane/lane.sv",
    "hardware/src/vlsu/addrgen.sv",
    "hardware/src/vlsu/vldu.sv",
    "hardware/src/vlsu/vstu.sv",
    "hardware/src/lane/operand_requester.sv",
    "hardware/src/lane/vector_regfile.sv",
)


def check_sources(ara, cfg):
    rev = subprocess.check_output(["git", "-C", str(ara), "rev-parse", "HEAD"], text=True).strip()
    if rev != cfg["rtl"]["revision"]:
        raise ValueError(f"recheck source evidence for Ara revision {rev}")
    subprocess.run(["git", "-C", str(ara), "diff", "--quiet", "HEAD", "--", *RTL_FILES], check=True)
    return [ara / p for p in RTL_FILES]


def inputs(folder: Path, config: Path):
    cfg = yaml.safe_load(config.read_text(encoding="utf-8"))
    sources = [config]
    raw = {}
    for step, names in (
        ("02", ("config.yaml", "array.csv", "shapes.csv")),
        (
            "03",
            ("config.yaml", "dma.csv", "blocks.csv", "events.csv", "segments.csv", "buffers.csv"),
        ),
    ):
        manifest = folder / f"{step}_manifest.json"
        record = json.loads(manifest.read_text(encoding="utf-8"))
        if (
            not record["checks"]["passed"]
            or record["run_id"] != folder.name
            or record["step"] != step
        ):
            raise ValueError(f"expected passing step {step} in this run")
        if step == "03":
            for path in sources[1:]:
                if (
                    fingerprint(path)
                    != record["input_sha256"][f"results/{folder.name}/{path.name}"]
                ):
                    raise ValueError("inconsistent handover from step 02 to 03")
        sources.append(manifest)
        for name in names:
            path = folder / f"{step}_{name}"
            if fingerprint(path) != record["artifact_sha256"][f"results/{folder.name}/{path.name}"]:
                raise ValueError(f"changed input {path.name}")
            sources.append(path)
            if name == "config.yaml":
                raw[step] = yaml.safe_load(path.read_text(encoding="utf-8"))
            else:
                rows = read_csv(path)
                if any(r["run_id"] != folder.name for r in rows):
                    raise ValueError("mixed run IDs")
                raw[path.stem[3:]] = rows
    inherited = raw["03"]["inherited"]
    if (
        any(cfg["rtl"][k] != v for k, v in inherited["ara"].items())
        or raw["02"]["TE"] != inherited["TE"]
        or raw["03"]["block"] != [64, 64, 64]
    ):
        raise ValueError("Ara parameters or tiling disagree with upstream")
    if cfg["assumptions"]["group_tiles"] != [2, 2] or cfg["assumptions"]["ticks_per_segment"] != 8:
        raise ValueError("expected 2x2 tile groups and eight ticks per segment")
    cfg["upstream"] = dict(run_id=folder.name, block=raw["03"]["block"], **inherited)
    return cfg, raw, sources


def group_by(rows, field):
    result = defaultdict(list)
    for row in rows:
        result[row[field]].append(row)
    return result


def instruction_groups(case, arrays, shapes):
    tile = Tiling(
        *(int(case[k]) for k in ("M", "N", "K", "M_b", "N_b", "K_b", "TE", "KMAX", "VLEN_bit"))
    )
    groups = tile.instructions()
    if case["step02_case_id"]:
        prev = arrays[case["step02_case_id"]]
        old = {
            (int(r["tm"]), int(r["tn"]), int(r["tk"])): int(r["count"])
            for r in shapes[prev["config_id"]]
        }
        if groups != old or any(
            case[k] != prev[k]
            for k in (
                "D",
                "P_K",
                "precision",
                "utilization_pct",
                "mac",
                "budget_cycles",
                "TE",
                "KMAX",
            )
        ):
            raise ValueError("step 02 shape or budget mismatch")
    return groups


def cycle_scale(case, assumptions):
    ticks = int(case["segments"]) * assumptions["ticks_per_segment"]
    cycles, rem = divmod(int(case["budget_cycles"]), ticks)
    if rem or cycles <= 0:
        raise ValueError("expected a positive whole number of cycles per tick")
    return cycles


def calculate(cfg, raw):
    rtl, assume = cfg["rtl"], cfg["assumptions"]
    port = rtl["port_bit"] // 8
    data = {k: [] for k in ("traffic", "windows", "intervals", "blocks", "phases")}
    arrays = {r["case_id"]: r for r in raw["array"]}
    shapes = group_by(raw["shapes"], "config_id")
    blocks = group_by(raw["blocks"], "case_id")
    traces = [group_by(raw[k], "trace_id") for k in ("segments", "events", "buffers")]
    for trace, cases in group_by(raw["dma"], "trace_id").items():
        segs, moves, buffers = (t[trace] for t in traces)
        if len({s["mac"] for s in segs}) != 1 or sum(int(s["mac"]) for s in segs) != int(
            cases[0]["mac"]
        ):
            raise ValueError("window scaling requires equal-work segments")
        ref = next(
            c
            for c in cases
            if all(int(c[k]) == assume["ref_" + k] for k in ("D", "P_K", "utilization_pct"))
        )
        ref_scale = cycle_scale(ref, assume)
        for mode in assume["spm_modes"]:
            ids = dict(
                run_id=ref["run_id"], trace_id=trace, window_set=f"{trace}_{mode}", spm_mode=mode
            )
            events = windows(segs, moves, buffers, ref, mode, assume)
            timeline = intervals(events, port, assume["dma_request_B"])
            high = maxima(timeline)
            q = totals(events)
            by_block = {k: totals(v) for k, v in group_by(events, "block_id").items()}
            phases = defaultdict(Counter)
            phase_info = {}
            for e in events:
                duration = e["end_tick"] - e["start_tick"]
                phases[e["phase"]][e["start_tick"], e["end_tick"]] += e["length_B"]
                phase_info[e["phase"]] = {key: e[key] for key in ("source", "direction", "action")}
                data["windows"].append(
                    dict(
                        **ids,
                        **e,
                        **vector_counts(e, ref, rtl),
                        ref_case_id=ref["case_id"],
                        ref_ready_cycle=e["start_tick"] * ref_scale,
                        ref_deadline_cycle=e["end_tick"] * ref_scale,
                        ref_budget_cycles=duration * ref_scale,
                    )
                )
            for x in timeline:
                data["intervals"].append(
                    dict(
                        **ids,
                        **x,
                        ref_cycles_per_tick=ref_scale,
                        ref_read_B_per_cycle=x["read_B_per_tick"] / ref_scale,
                        ref_write_B_per_cycle=x["write_B_per_tick"] / ref_scale,
                        ref_total_B_per_cycle=x["total_B_per_tick"] / ref_scale,
                    )
                )
            for case in cases:
                prev = case["case_id"]
                scale = cycle_scale(case, assume)
                budget = int(case["budget_cycles"])
                if any(q[k] != int(case[k]) for k in ("dma_in_B", "dma_out_B", "dma_B")):
                    raise ArithmeticError("DMA mismatch")
                groups = instruction_groups(case, arrays, shapes)
                for shape in groups:
                    register_groups(shape, rtl, assume)
                common = dict(
                    **ids, step03_case_id=prev, spm_case_id=f"{prev}_{mode}", cycles_per_tick=scale
                )
                for b in blocks[prev]:
                    block = by_block[int(b["block_id"])]
                    if block["dma_B"] != int(b["dma_B"]):
                        raise ArithmeticError("block volume mismatch")
                    duration = int(float(b["budget_cycles"]))
                    data["blocks"].append(
                        dict(
                            **common,
                            scope="output_block",
                            block_id=int(b["block_id"]),
                            budget_cycles=duration,
                            **block,
                            **rates(block, duration),
                        )
                    )
                for phase, spans in phases.items():
                    duration = sum((hi - lo) * scale for lo, hi in spans)
                    data["phases"].append(
                        dict(
                            **common,
                            scope="phase",
                            phase=phase,
                            **phase_info[phase],
                            windows=len(spans),
                            length_B=sum(spans.values()),
                            active_cycles=duration,
                            mean_B_per_cycle=sum(spans.values()) / duration,
                            max_B_per_cycle=max(
                                v / ((hi - lo) * scale) for (lo, hi), v in spans.items()
                            ),
                        )
                    )
                peaks = {
                    f"max_{k.replace('_per_tick','_per_cycle')}": v / scale
                    if k.endswith("_per_tick")
                    else v
                    for k, v in high.items()
                }
                params = {
                    k: case[k]
                    for k in (
                        "scenario",
                        "M",
                        "N",
                        "K",
                        "M_b",
                        "N_b",
                        "K_b",
                        "TE",
                        "precision",
                        "strategy",
                        "keep",
                        "order",
                        "copies_A",
                        "copies_B",
                        "copies_C",
                        "spm_reserved_B",
                        "D",
                        "P_K",
                        "utilization_pct",
                        "mac",
                        "peak_mac_per_cycle",
                        "target_mac_per_cycle",
                    )
                }
                for vmode in assume["vrf_modes"]:
                    case_id = f"{prev}_{mode}_{vmode}"
                    parent = (
                        f"{prev}_{mode}_local"
                        if vmode == "broadcast"
                        else (
                            f"{prev}_reuse_local"
                            if mode == "reload"
                            else f"{case['parent_case_id']}_reuse_local"
                            if case["parent_case_id"]
                            else ""
                        )
                    )
                    internal = feed(
                        groups,
                        int(case["D"]),
                        int(case["P_K"]),
                        int(case["input_B"]),
                        budget,
                        vmode,
                        rtl,
                    )
                    vrf_limit = rtl["NrLanes"] * rtl["banks_per_lane"] * rtl["ELEN_bit"] // 8
                    vrf_rw = (internal["vrf_word_read_B"] + q["ab_load_B"]) / budget
                    data["traffic"].append(
                        dict(
                            case_id=case_id,
                            parent_case_id=parent,
                            **common,
                            scope="layer",
                            vrf_mode=vmode,
                            vrf_bank_limit_B_per_cycle=vrf_limit,
                            vrf_word_rw_B_per_cycle=vrf_rw,
                            vrf_word_rw_over_limit=vrf_rw > vrf_limit,
                            **params,
                            budget_cycles=budget,
                            **q,
                            **rates(q, budget),
                            **pressure(q, budget, rtl),
                            **internal,
                            **peaks,
                        )
                    )
    return data


def main():
    from experiments.step04_report import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--ara-root", type=Path, default=ARA)
    args = parser.parse_args()
    run = Run(args.run_id, "04")
    cfg, raw, sources = inputs(run.results, args.config.resolve())
    ara = args.ara_root.resolve()
    sources.extend(check_sources(ara, cfg))
    cfg["ara_root"] = str(ara)
    data = calculate(cfg, raw)
    (run.results / "04_config.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    for name, rows in data.items():
        write_csv(run.results / f"04_{name}.csv", rows)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step04.py")
    passed = run.record["tests"]["exit_code"] == 0
    render(run, cfg, passed)
    sources.extend(
        ROOT / p
        for p in (
            "models/traffic.py",
            "models/feed.py",
            "models/tiling.py",
            "models/dma.py",
            "models/working_set.py",
            "experiments/step04.py",
            "experiments/step04_report.py",
            "experiments/step04_report.md",
            "experiments/common.py",
            "tests/test_step04.py",
            "pyproject.toml",
            "../../plan/GEMM_Roofline分析计划.md",
            "../../note/Zvt矩阵扩展_spec阅读笔记.md",
        )
    )
    run.finish(
        sources,
        passed=passed,
        rows={k: len(v) for k, v in data.items()},
        rtl_revision=cfg["rtl"]["revision"],
        window_sets=len({r["window_set"] for r in data["traffic"]}),
    )
    print(run.manifest)
    print(run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
