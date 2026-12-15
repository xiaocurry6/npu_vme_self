"""Step 07. Replay logical lifetimes, assign addresses and audit physical bank usage."""
import argparse
import csv
import json
import os
from collections import defaultdict
from pathlib import Path
from dataclasses import replace
from math import isclose
import yaml

from experiments.common import ROOT, Run, read_csv, write_csv, fingerprint
from models import layout, dma, traffic, roofline
from models.working_set import working_set

CONFIG = ROOT / "configs/layout.yaml"
SHAPE = ("M_b", "N_b", "K_b", "TE", "strategy", "keep", "copies")
PARAMS = (
    "M",
    "N",
    "K",
    "precision",
    *SHAPE,
    "order",
    "D",
    "P_K",
    "utilization_pct",
    "dma_eff",
    "capacity_KiB",
    "banks",
    "word_bits",
    "port",
    "priority",
    "upstream_risks",
    "spm_reserved_B",
    "spm_peak_B",
)


def inputs(folder, config):
    cfg = yaml.safe_load(config.read_text())
    sources = [config]
    paths = {}
    for step, files in (
        ("01", ["reference.csv"]),
        ("03", ["config.yaml"]),
        ("05", ["config.yaml", "shortlist.csv", "windows.csv"]),
        ("06", ["config.yaml", "candidates.csv"]),
    ):
        mf = folder / f"{step}_manifest.json"
        rec = json.loads(mf.read_text())
        if (rec["run_id"], rec["step"], rec["checks"]["passed"]) != (folder.name, step, True):
            raise ValueError(f"invalid step {step} manifest")
        for f in sources[1:]:
            key = f"results/{folder.name}/{f.name}"
            if key in rec["input_sha256"] and fingerprint(f) != rec["input_sha256"][key]:
                raise ValueError("handover mismatch")
        sources.append(mf)
        for filename in files:
            p = folder / f"{step}_{filename}"
            if fingerprint(p) != rec["artifact_sha256"][f"results/{folder.name}/{p.name}"]:
                raise ValueError(f"changed input {p.name}")
            paths[p.stem] = p
            sources.append(p)
    sweep = yaml.safe_load(paths["05_config"].read_text())
    sram = yaml.safe_load(paths["06_config"].read_text())
    ref = next(
        r
        for r in read_csv(paths["01_reference"])
        if r["case_id"] == cfg["reference"]["step01_case_id"] and r["metric"] == "spm_reserved_B"
    )
    cfg.update(
        run_id=folder.name,
        working_set=yaml.safe_load(paths["03_config"].read_text())["logical_model"],
        sweep=sweep,
        sram=sram["assumptions"],
        section44=ref,
    )
    beat = cfg["assumptions"]["request_B"]
    if not (
        beat == sweep["windows"]["dma_request_B"] == sweep["rtl"]["port_bit"] // 8
        and sram["assumptions"]["byte_write_enable"]
        and not cfg["assumptions"]["merge_requests"]
        and cfg["assumptions"]["include_last_row_pad"]
    ):
        raise ValueError("inconsistent transfer assumptions")
    prev = {(r["case_id"], r["capacity_KiB"]): r for r in read_csv(paths["05_shortlist"])}
    rows = read_csv(paths["06_candidates"])
    if (
        len({x["case_id"] for x in rows}) != len(rows)
        or len(rows) != rec["checks"]["rows"]["candidates"]
    ):
        raise ValueError("invalid candidate count")
    demand = defaultdict(list)
    for r in rows:
        p = prev[r["step05_case_id"], r["capacity_KiB"]]
        if (
            r["eligible"] != "True"
            or r["run_id"] != folder.name
            or r["keep"] != "none"
            or any(r[k] != p[k] for k in PARAMS if k in p)
            or int(r["bank_B"]) * int(r["banks"]) != int(r["capacity_KiB"]) * 1024
            or int(r["depth_words"]) * int(r["word_B"]) != int(r["bank_B"])
        ):
            raise ValueError("upstream mismatch")
        demand[r["step05_case_id"]]
    with paths["05_windows"].open() as f:
        for r in csv.DictReader(f):
            if r["case_id"] in demand:
                demand[r["case_id"]].append(
                    (
                        int(r["start_tick"]),
                        int(r["end_tick"]),
                        r["active"],
                        float(r["read_B_per_tick"]),
                        float(r["write_B_per_tick"]),
                        int(r["ticks_per_block"]),
                    )
                )
    return cfg, rows, demand, sources


def regenerate(cfg, r):
    copies = tuple(map(int, r["copies"]))
    plan, a = roofline.setup(
        cfg["sweep"], *(int(r[k]) for k in SHAPE[:4]), r["strategy"], r["keep"]
    )
    full = replace(plan, tile=replace(plan.tile, M=int(r["M"]), N=int(r["N"])))
    moves, _ = dma.generate(full)
    buffers, ws = working_set(moves, copies)
    shapes, states = layout.lives(buffers)
    # Step 04 constructs the same logical rectangles independent of replica count.
    double = copies[2] == 2
    events, _, epochs = roofline.trace(plan, a, 3 if double else 1)
    ticks = a["ticks_per_segment"]
    period = ticks * epochs
    if not double:
        events, period = roofline.single_c(events, epochs, ticks, copies)
    slot_map = {b["allocation_id"]: b["slot"] for b in buffers}
    for e in events:
        e["slot"] = slot_map[e["allocation_id"]]
        # With 221 the first input is the next iteration's prefetch at the periodic seam.
        e["next_period"] = r["copies"] == "221" and e["epoch"] == 1 and e["action"] == "dma_in"
    return buffers, ws, shapes, states, events, period, epochs


def probes(cfg):
    ref = cfg["section44"]
    plan, _ = roofline.setup(dict(cfg["sweep"], layer=[64, 128, 256]), 64, 64, 32, 32, "A", "none")
    moves, _ = dma.generate(replace(plan, tile=replace(plan.tile, N=128)))
    buffers, ws = working_set(moves)
    shapes, states = layout.lives(buffers)
    r = cfg["reference"]
    w, n = r["word_B"], r["banks"]
    slots = layout.place(
        shapes, n, r["bank_KiB"] * 1024 // w, w, "pingpong", cfg["variants"][0], "ACB"
    )
    banks = layout.footprints(slots, states, n)
    if ws["spm_reserved_B"] != int(ref["hand"]) or [b["live_peak_B"] for b in banks] != [
        24576,
        24576,
    ]:
        raise ArithmeticError("section 4.4 mismatch")
    return [
        dict(run_id=cfg["run_id"], step01_case_id=ref["case_id"], **(b | slots[b["slot"]].export()))
        for b in buffers
    ]


def calculate(cfg, rows, demand, folder):
    grouped = defaultdict(list)
    for r in rows:
        grouped[tuple(r[k] for k in SHAPE)].append(r)
    run = cfg["run_id"]
    beat = cfg["assumptions"]["request_B"]
    counts = defaultdict(int)
    streams = {}

    def emit(name, row):
        if name not in streams:
            f = (folder / f"07_{name}.csv").open("x", encoding="utf-8", newline="")
            writer = csv.DictWriter(f, fieldnames=row.keys(), lineterminator="\n")
            streams[name] = f, writer
            writer.writeheader()
        streams[name][1].writerow(row)
        counts[name] += 1

    try:
        for b in probes(cfg):
            emit("reference", b)
        for i, (key, candidates) in enumerate(sorted(grouped.items())):
            tid = f"t{i:02d}"
            buffers, ws, shapes, states, events, period, epochs = regenerate(cfg, candidates[0])
            for b in buffers:
                emit("lifetimes", dict(run_id=run, trace_id=tid, **b))
            for e in events:
                emit(
                    "events",
                    dict(
                        run_id=run,
                        trace_id=tid,
                        **{
                            k: e[k]
                            for k in (
                                "block_id",
                                "epoch",
                                "group_id",
                                "phase",
                                "action",
                                "direction",
                                "allocation_id",
                                "slot",
                                "offset_B",
                                "rows",
                                "row_B",
                                "row_stride_B",
                                "repeat",
                                "length_B",
                                "start_tick",
                                "end_tick",
                                "next_period",
                            )
                        },
                    ),
                )
            del buffers
            expected = [
                (
                    x["start_tick"],
                    x["end_tick"],
                    x["active"],
                    x["read_B_per_tick"],
                    x["write_B_per_tick"],
                    period,
                )
                for x in traffic.intervals(events, beat, beat)
            ]
            cache = {}
            for r in candidates:
                if (
                    any(ws[k] != int(r[k]) for k in ("spm_reserved_B", "spm_peak_B"))
                    or expected != demand[r["step05_case_id"]]
                ):
                    raise ValueError("window or liveness mismatch " + r["case_id"])
                scale = float(r["block_budget_cycles"]) / period
                n, depth, w = (int(r[k]) for k in ("banks", "depth_words", "word_B"))
                copies = tuple(map(int, r["copies"]))
                for policy in cfg["policies"]:
                    if not layout.applicable(policy, n, copies):
                        continue
                    for v in cfg["variants"] + (cfg["extra_64"] if w == 8 else []):
                        suffix = v["suffix"]
                        base = r["case_id"] + "_"
                        cid = base + policy + "_" + suffix
                        parent = (
                            base + policy + "_base"
                            if suffix != "base"
                            else (base + "striped_base" if policy != "striped" else "")
                        )
                        ck = (n, depth, w, r["port"], policy, suffix)
                        if ck not in cache:
                            slots = layout.place(
                                shapes, n, depth, w, policy, v, cfg["assumptions"]["tensor_order"]
                            )
                            banks = layout.footprints(slots, states, n)
                            access = layout.analyze_access(slots, events, n, beat, r["port"])
                            cache[ck] = (slots, banks, access)
                        slots, banks, access = cache[ck]
                        ids = dict(run_id=run, case_id=cid, trace_id=tid)
                        for s in slots.values():
                            emit("slots", dict(**ids, **s.export()))
                        if r["case_id"] == cfg["reference"]["focus"] and policy == "striped":
                            for j in range(shapes["A0"][0]):
                                for name in ("A0", "B0"):
                                    s = slots[name]
                                    bank, row, lane = s.address(j * s.stride_B)
                                    emit(
                                        "stride",
                                        dict(
                                            **ids,
                                            variant=suffix,
                                            slot=name,
                                            input_row=j,
                                            stride_B=s.stride_B,
                                            address_B=s.base_B + j * s.stride_B,
                                            bank=bank,
                                            bank_row=row,
                                            byte_lane=lane,
                                        ),
                                    )
                        for b, x in zip(banks, access):
                            emit(
                                "bank_usage",
                                dict(
                                    **ids,
                                    **b,
                                    **x,
                                    peak_ops_per_cycle=x["peak_ops_per_tick"] / scale,
                                ),
                            )
                        pad = sum(b["padding_B"] for b in banks)
                        gaps = sum(b["gap_B"] for b in banks)
                        reserved = sum(b["reserved_B"] for b in banks)
                        if reserved != ws["spm_reserved_B"] + pad:
                            raise ArithmeticError("padding accounting")
                        worst = max(b["high_water_B"] for b in banks)
                        capacity_ok = worst <= depth * w
                        alignment = cfg["sweep"]["windows"]["row_alignment_B"]
                        aligned = all(
                            not (slot.base_B % alignment or slot.stride_B % alignment)
                            for slot in slots.values()
                        )
                        intensity = max(x["peak_ops_per_tick"] for x in access) / scale
                        requests = sum(e["length_B"] for e in events) // beat
                        # First word of corresponding A and B rows, conditional on concurrent reads.
                        x, y = slots["A0"], slots["B0"]
                        probe_rows = min(x.rows, y.rows)
                        collisions = sum(
                            x.address(j * x.stride_B)[0] == y.address(j * y.stride_B)[0]
                            for j in range(probe_rows)
                        )
                        emit(
                            "layout",
                            dict(
                                **ids,
                                parent_case_id=parent,
                                step06_case_id=r["case_id"],
                                step05_case_id=r["step05_case_id"],
                                **{k: r[k] for k in PARAMS},
                                policy=policy,
                                **v,
                                word_B=w,
                                bank_B=depth * w,
                                scope="three_blocks" if copies[2] == 2 else "periodic_block",
                                epochs_per_block=epochs,
                                ticks_per_block=period,
                                cycles_per_tick=scale,
                                reserved_B=reserved,
                                padding_B=pad,
                                gap_B=gaps,
                                footprint_B=reserved + gaps,
                                max_live_bank_B=max(b["live_peak_B"] for b in banks),
                                max_high_water_B=worst,
                                min_free_B=depth * w - worst,
                                capacity_ok=capacity_ok,
                                row_alignment_B=alignment,
                                aligned=aligned,
                                requests=requests,
                                cross_word_requests=requests if beat > w else 0,
                                partial_writes=sum(x["partial_writes"] for x in access),
                                paired_rows=probe_rows,
                                same_start_bank=collisions,
                                peak_ops_per_cycle=intensity,
                                status="overflow"
                                if not capacity_ok
                                else "pressure"
                                if intensity > 1 + 1e-10
                                else "static_fit",
                            ),
                        )
    finally:
        for f, _ in streams.values():
            f.close()
    return dict(counts)


def main():
    from experiments.step07_report import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    run = Run(args.run_id, "07")
    cfg, rows, demand, sources = inputs(run.results, args.config.resolve())
    (run.results / "07_config.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True)
    )
    counts = calculate(cfg, rows, demand, run.results)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step07.py")
    passed = run.record["tests"]["exit_code"] == 0
    render(run, cfg, passed)
    sources.extend(
        ROOT / x
        for x in (
            "models/layout.py",
            "models/working_set.py",
            "models/dma.py",
            "models/roofline.py",
            "models/traffic.py",
            "models/feed.py",
            "models/array.py",
            "models/tiling.py",
            "experiments/common.py",
            "experiments/step07.py",
            "experiments/step07_report.py",
            "tests/test_step07.py",
            "pyproject.toml",
            "../../plan/GEMM_Roofline分析计划.md",
        )
    )
    run.finish(sources, passed=passed, rows=counts, candidates=len(rows))
    print(run.manifest, run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
