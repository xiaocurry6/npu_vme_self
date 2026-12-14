"""Step 06. Compare equal-capacity SRAM port organizations on the step 05 shortlist."""
import argparse
import csv
import json
import os
from collections import Counter, defaultdict
from fractions import Fraction
from math import isclose
from pathlib import Path
import yaml

from experiments.common import ROOT, Run, fingerprint, read_csv, write_csv
from models.sram import SRAM

CONFIG = ROOT / "configs/sram.yaml"
KEYS = (
    "M",
    "N",
    "K",
    "precision",
    "M_b",
    "N_b",
    "K_b",
    "TE",
    "strategy",
    "keep",
    "order",
    "D",
    "P_K",
    "utilization_pct",
    "copies",
    "dma_eff",
    "profile_id",
    "spm_reserved_B",
    "spm_peak_B",
)
FIELDS = ("read", "write", "total")


def organizations(cfg, capacity):
    a = cfg["assumptions"]
    for bits in cfg["word_bits"]:
        for port, desc in cfg["ports"].items():
            limits = tuple(desc[k] for k in ("shared", "read", "write"))
            if limits != {"1RW": (1, 0, 0), "1R1W": (0, 1, 1)}[port] or a["allocation_words"] != 1:
                raise ValueError("unsupported port or allocation unit")
            for n in desc["banks"]:
                yield SRAM(
                    capacity, n, bits, port, a["read_latency_cycles"], a["byte_write_enable"]
                )


def inputs(folder, path):
    cfg = yaml.safe_load(path.read_text())
    manifest = folder / "05_manifest.json"
    rec = json.loads(manifest.read_text())
    if (rec["step"], rec["run_id"], rec["checks"]["passed"]) != ("05", folder.name, True):
        raise ValueError("step 05 in this run must pass")
    files = [
        folder / ("05_" + s)
        for s in ("config.yaml", "shortlist.csv", "windows.csv", "profiles.csv")
    ]
    for f in files:
        if fingerprint(f) != rec["artifact_sha256"][f"results/{folder.name}/{f.name}"]:
            raise ValueError(f"modified input {f.name}")
    prior = yaml.safe_load(files[0].read_text())
    if cfg["capacity_KiB"] != prior["capacity_KiB"] or prior["run_id"] != folder.name:
        raise ValueError("capacity grid or run mismatch")
    cfg.update(
        run_id=folder.name,
        upstream={
            k: prior[k]
            for k in ("layer", "precision", "units", "layout", "assumptions", "windows", "rtl")
        },
    )
    selected = read_csv(files[1])
    if (
        len({x["selection_id"] for x in selected}) != len(selected)
        or len(selected) != rec["checks"]["shortlist"]
    ):
        raise ValueError("invalid selection IDs")
    points = {}
    selections = defaultdict(list)
    for s in selected:
        cid = s["case_id"]
        cap = int(s["capacity_KiB"])
        if s["run_id"] != folder.name or cap not in cfg["capacity_KiB"]:
            raise ValueError("inconsistent selection")
        original = points.setdefault(cid, s)
        if any(
            s[k] != original[k]
            for k in s
            if k not in ("selection_id", "kind", "fixed", "subset", "capacity_KiB")
        ):
            raise ValueError("inconsistent duplicate")
        selections[cid, cap].append(s)
    needed = {s["profile_id"] for s in selected}
    with files[3].open() as f:
        profiles = {r["profile_id"]: r for r in csv.DictReader(f) if r["profile_id"] in needed}
    spans = defaultdict(dict)
    ids = Counter()
    with files[2].open() as f:
        for w in csv.DictReader(f):
            cid = w["case_id"]
            if w["run_id"] != folder.name or cid not in points or ids[cid] != int(w["interval_id"]):
                raise ValueError("unexpected window or ID")
            ids[cid] += 1
            ticks = int(w["end_tick"]) - int(w["start_tick"])
            if ticks <= 0:
                raise ValueError("empty interval")
            key = (
                w["scope"],
                w["ticks_per_block"],
                ticks,
                w["active"],
                w["read_B_per_tick"],
                w["write_B_per_tick"],
            )
            if key not in spans[cid]:
                period = int(w["ticks_per_block"])
                # Step 05 spreads each transfer across an integral number of ticks.
                # Reconstruct the ratios rather than ceil a floating-point artifact.
                duration = Fraction(points[cid]["block_budget_cycles"]) * ticks / period
                r, b = (Fraction(v).limit_denominator(period) * ticks for v in key[-2:])
                for name, amount in zip(FIELDS, (r, b, r + b)):
                    if not isclose(
                        float(amount / duration), float(w[name + "_B_per_cycle"]), rel_tol=1e-12
                    ):
                        raise ArithmeticError("inconsistent interval")
                spans[cid][key] = (duration, r, b, [])
            spans[cid][key][-1].append(w["interval_id"])
    if sum(ids.values()) != rec["checks"]["windows"] or points.keys() != spans.keys():
        raise ValueError("missing window data")
    for cid, s in points.items():
        p = profiles[s["profile_id"]]
        if p["run_id"] != folder.name or any(p[k] != s[k] for k in KEYS if k in p):
            raise ValueError("profile mismatch")
        blocks = int(p["blocks"])
        scale = 3 if s["copies"] == "222" else 1
        for i, name in enumerate(FIELDS, 1):
            field = f"spm_{name}_B"
            size = int(p[field])
            if size % blocks or Fraction(size) / Fraction(p["budget_cycles"]) != Fraction(
                s[field + "_per_cycle"]
            ):
                raise ArithmeticError("average demand mismatch")
            if i < 3:
                volume = sum(v[i] * len(v[-1]) for v in spans[cid].values())
                if volume * blocks != size * scale:
                    raise ArithmeticError("window integral mismatch")
            peak = max(
                (r if i == 1 else w if i == 2 else r + w) / t for t, r, w, _ in spans[cid].values()
            )
            if not isclose(peak, float(s[f"max_{name}_B_per_cycle"]), rel_tol=1e-12):
                raise ArithmeticError("window peak mismatch")
    return cfg, selections, profiles, spans, [path, manifest, *files]


def window_rows(cfg, cid, spans, org):
    for i, (key, (t, r, w, ids)) in enumerate(spans.items()):
        rd, wr, cycles = org.service(r, w)
        rates = (r / t, w / t)
        pressure = org.load(*rates)
        yield dict(
            run_id=cfg["run_id"],
            step05_case_id=cid,
            organization=org.name,
            group_id=i,
            scope=key[0],
            active=key[3],
            interval_ids="|".join(ids),
            occurrences=len(ids),
            budget_cycles=float(t),
            read_B=float(r),
            write_B=float(w),
            read_B_per_cycle=float(rates[0]),
            write_B_per_cycle=float(rates[1]),
            total_B_per_cycle=float(sum(rates)),
            read_words_lb=rd,
            write_words_lb=wr,
            min_banks=org.min_banks(*rates),
            service_cycles_lb=cycles,
            margin_B_per_cycle=float(org.direction_peak - pressure),
            rate_pass=pressure <= org.direction_peak,
            service_pass=cycles <= t,
        )


def row(cfg, records, p, org, windows):
    s = records[0]
    cid = s["case_id"]
    prefix = f"{cid}_c{org.capacity_KiB}_"
    if org.port == "1R1W":
        parent = prefix + f"1RW_n1_w{org.word_bits}"
    elif org.word_bits != 128:
        parent = prefix + f"1RW_n{org.banks}_w128"
    elif org.banks != 1:
        parent = prefix + "1RW_n1_w128"
    else:
        parent = ""
    read, write = (int(p[f"spm_{x}_B"]) for x in ("read", "write"))
    budget = Fraction(p["budget_cycles"])
    rates = read / budget, write / budget
    blocks = int(p["blocks"])
    average = org.direction_peak - org.load(*rates)
    worst = min(windows, key=lambda x: x["margin_B_per_cycle"])
    mw = max(x["min_banks"] for x in windows)
    fails = sum(x["occurrences"] for x in windows if not (x["rate_pass"] and x["service_pass"]))
    slack = org.capacity_B - int(s["spm_reserved_B"])
    risk = [
        k
        for k in (
            "window_dma_exceeds",
            "window_ara_exceeds",
            "window_compute_exceeds",
            "ara_serial_over_port",
        )
        if s[k] == "True"
    ]
    if float(s["max_ara_rw_B_per_cycle"]) > cfg["upstream"]["rtl"]["port_bit"] / 8 + 1e-10:
        risk.append("window_ara_serial")
    fail = []
    if s["status"] == "reject":
        fail.append("step05")
    if slack < 0:
        fail.append("capacity")
    if average < 0:
        fail.append("average")
    if fails:
        fail.append("window")
    return dict(
        run_id=cfg["run_id"],
        case_id=prefix + org.name,
        parent_case_id=parent,
        step05_case_id=cid,
        step05_parent_case_id=s["parent_case_id"],
        selection_ids="|".join(r["selection_id"] for r in records),
        **{k: s[k] for k in KEYS},
        step05_reason=s["reason"],
        upstream_risks="|".join(risk),
        capacity_KiB=org.capacity_KiB,
        capacity_B=org.capacity_B,
        capacity_margin_B=slack,
        organization=org.name,
        port=org.port,
        banks=org.banks,
        word_bits=org.word_bits,
        word_B=org.word_B,
        bank_B=org.bank_B,
        depth_words=org.depth_words,
        allocation_B=org.word_B,
        read_latency_cycles=org.read_latency_cycles,
        byte_write_enable=org.byte_write_enable,
        direction_peak_B_per_cycle=org.direction_peak,
        peak_B_per_cycle=org.peak,
        layer_budget_cycles=p["budget_cycles"],
        layer_read_B=read,
        layer_write_B=write,
        layer_service_cycles_lb=org.service(read, write)[2],
        block_budget_cycles=p["block_budget_cycles"],
        block_service_cycles_lb=org.service(read // blocks, write // blocks)[2],
        **{f"spm_{k}_B_per_cycle": s[f"spm_{k}_B_per_cycle"] for k in FIELDS},
        avg_read_margin_B_per_cycle=float(org.direction_peak - rates[0]),
        avg_write_margin_B_per_cycle=float(org.direction_peak - rates[1]),
        avg_margin_B_per_cycle=float(average),
        avg_min_banks=org.min_banks(*rates),
        **{f"max_{k}_B_per_cycle": s[f"max_{k}_B_per_cycle"] for k in FIELDS},
        max_offered_read_B=s["max_offered_read_B"],
        max_offered_write_B=s["max_offered_write_B"],
        max_offered_total_B=s["max_offered_total_B"],
        window_min_banks=mw,
        worst_group_id=worst["group_id"],
        worst_interval_id=worst["interval_ids"].split("|")[0],
        worst_budget_cycles=worst["budget_cycles"],
        worst_service_cycles_lb=worst["service_cycles_lb"],
        window_margin_B_per_cycle=worst["margin_B_per_cycle"],
        failed_intervals=fails,
        avg_pass=average >= 0,
        window_pass=not fails,
        capacity_pass=slack >= 0,
        reason="|".join(fail),
        eligible=not fail,
    )


def access_checks(cfg):
    """Directed word-boundary probes, independent of application traffic."""
    for bits in cfg["word_bits"]:
        for be in (True, False):
            org = SRAM(cfg["capacity_KiB"][0], 1, bits, "1RW", byte_write_enable=be)
            for offset, size in cfg["access_checks"]:
                for write in (False, True):
                    reads, writes, partials = org.access(offset, size, write)
                    yield dict(
                        run_id=cfg["run_id"],
                        scope="isolated_request",
                        word_bits=bits,
                        port=org.port,
                        banks=org.banks,
                        byte_write_enable=be,
                        offset_B=offset,
                        length_B=size,
                        direction="W" if write else "R",
                        read_words=reads,
                        write_words=writes,
                        partial_write_words=partials,
                        service_cycles_lb=org.cycles(reads, writes),
                    )


def calculate(cfg, selections, profiles, spans):
    summary, detail, candidates = [], [], []
    cache = {}
    for (cid, capacity), records in sorted(selections.items()):
        profile = profiles[records[0]["profile_id"]]
        group = []
        for org in organizations(cfg, capacity):
            # Port service depends on the organization and demand, not total depth.
            key = (cid, org.name)
            if key not in cache:
                cache[key] = list(window_rows(cfg, cid, spans[cid], org))
                detail.extend(cache[key])
            group.append(row(cfg, records, profile, org, cache[key]))
        lowest = {}
        for r in group:
            if r["eligible"] and r["banks"] > 1:
                lowest.setdefault(r["word_bits"], r["banks"])
        for r in group:
            why = []
            if r["eligible"]:
                if r["banks"] == 1:
                    why.append("port_control")
                if r["word_bits"] == 128 and any(x["kind"] == "K_control" for x in records):
                    why.append("K_control")
                if lowest.get(r["word_bits"]) == r["banks"]:
                    why.append("smallest_multi")
                if (r["banks"], r["word_bits"]) in ((2, 128), (4, 64)):
                    why.append("equal_peak")
            r["handover"] = "|".join(why)
            r["priority"] = ("review" if r["upstream_risks"] else "primary") if why else ""
            if why:
                candidates.append(r)
        summary.extend(group)
    return dict(
        sram=summary, windows=detail, candidates=candidates, access=list(access_checks(cfg))
    )


def main():
    from experiments.step06_report import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    run = Run(args.run_id, "06")
    cfg, selections, profiles, spans, sources = inputs(run.results, args.config.resolve())
    data = calculate(cfg, selections, profiles, spans)
    (run.results / "06_config.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True)
    )
    for key, rows in data.items():
        write_csv(run.results / f"06_{key}.csv", rows)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step06.py")
    passed = run.record["tests"]["exit_code"] == 0
    render(run, cfg, passed)
    sources.extend(
        ROOT / f
        for f in (
            "models/sram.py",
            "experiments/common.py",
            "experiments/step06.py",
            "experiments/step06_report.py",
            "tests/test_step06.py",
            "pyproject.toml",
            "../../plan/GEMM_Roofline分析计划.md",
        )
    )
    run.finish(
        sources,
        passed=passed,
        points=len(selections),
        cases=len(spans),
        rows={k: len(v) for k, v in data.items()},
        eligible=sum(r["eligible"] for r in data["sram"]),
    )
    print(run.manifest, run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
