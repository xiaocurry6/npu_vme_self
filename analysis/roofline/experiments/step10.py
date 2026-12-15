"""Evidence joins for the single-tile design review. No simulation reruns."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import yaml
from experiments.common import ROOT, Run, fingerprint, write_csv
from experiments.step10_report import publish

REJECT = "s116740_c128_1RW_n2_w128_pingpong_base"
PASS, FAIL, UNKNOWN = "模型下满足目标", "理论不可达", "信息不足待验证"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inputs(folder):
    paths = []
    for n in range(1, 10):
        step = f"{n:02}"
        path = folder / f"{step}_manifest.json"
        m = json.loads(path.read_text())
        require(
            m["run_id"] == folder.name
            and m["step"] == step
            and m["checks"]["passed"]
            and m["tests"]["exit_code"] == 0,
            step,
        )
        paths.append(path)
        for name, h in m["artifact_sha256"].items():
            p = ROOT / name
            require(fingerprint(p) == h, name)
            paths.append(p)
        for suffix in ("config.yaml", "tests.txt"):
            require(folder / f"{step}_{suffix}" in paths, step)
        require(any(p.name.startswith(step + "_") and p.suffix == ".md" for p in paths), step)
    return paths


def rows(folder, name):
    with (folder / (name + ".csv")).open(newline="") as f:
        for r in csv.DictReader(f):
            require(r["run_id"] == folder.name and None not in r.values(), name)
            yield r


def index(records, key="case_id"):
    result = {}
    for r in records:
        k = r[key]
        require(k and k not in result, "missing or duplicate " + k)
        result[k] = r
    return result


def match(a, b, fields):
    for k in fields.split():
        require(a[k] == b[k], f"{k}: {a[k]} != {b[k]}")


def close(a, b):
    require(math.isclose(float(a), float(b)), f"{a} != {b}")


def pair(r, u, layout=None, prof=None, timing=None):
    """Normalize both upstream schemas, retaining blank cells for missing observations."""
    base = layout is None
    t = r if base else timing
    l = r if base else layout
    source = t or l
    cid = source["case_id"] + f"_u{u}"
    peak = int(r["D"]) ** 2 * int(r["P_K"])
    goal = peak * u / 100
    mac = int(r["M"]) * int(r["N"]) * int(r["K"])
    budget = mac / goal
    size = 4 // int(r["KMAX"]) if base else 2
    entry = 2 * int(r["D"]) * int(r["P_K"]) * size
    if base:
        close(r["u_mn"], 1)
        close(r["u_k"], 1)
        close(r["peak"], peak)
        close(r["mac"], mac)
        close(r["ideal_cycles"], mac / peak)
        used = 2 * 64**2 * (2 * size + 4)
        dma = float(r["dma"])
        req = int(r["dma_B"]) / budget
        close(req, r[f"dma_req{u}"])
        read = int(r["spm_read_B"]) / budget
        write = int(r["spm_write_B"]) / budget
        vrf = int(r["vrf_read_B"]) / budget
        rw = goal * 256 / float(r["vrf_roof"])
        roof = float(r["roof"])
        limit = r["limit"]
        high = int(r["bank_max_B"])
        load = int(r["ara_load_B"]) / budget
        store = int(r["ara_store_B"]) / budget
        close(int(r["array_input_B"]) / mac * peak, entry)
    else:
        close(prof["budget_cycles"], budget)
        close(prof["array_peak_B_per_cycle"], entry)
        used = int(l["reserved_B"])
        close(used - int(l["padding_B"]), r["spm_reserved_B"])
        dma = float(r["dma_eff"])
        req, read, write, vrf, rw, load, store = [
            float(prof[k + "_B_per_cycle"])
            for k in ("dma", "spm_read", "spm_write", "vrf_read", "vrf_rw", "ara_load", "ara_store")
        ]
        close(req, r["dma_B_per_cycle"])
        roof = float(r["P_roof"])
        limit = r["bottleneck"]
        high = int(l["max_high_water_B"])
    close(read, req)
    close(write, req)
    close(load + store, req)
    close(r["shape_roof"], peak)
    cap = int(l["capacity_KiB"])
    banks = int(l["banks"])
    overflow = max(0, high - cap * 1024 // banks)
    physical = dict(
        dma=req - dma,
        ara_load=load - 16,
        ara_store=store - 16,
        vrf=rw - 256,
        spm=read + write - banks * int(l["word_bits"]) // 8 * (2 if l["port"] == "1R1W" else 1),
    )
    blockers = [k for k, v in physical.items() if v > 1e-9]
    if overflow:
        blockers.append("capacity")
    cycles = int(t["cycles"]) if t else None
    util = mac / peak / cycles if t else None
    if t:
        close(t["utilization"], util)
        require(util * peak <= roof + 1e-8, cid)
        require((cycles <= budget) == (t[f"pass{u}" if base else "target_met"] == "True"), cid)
        require(not blockers or cycles > budget, cid)
        if not base:
            close(t["read_B_per_cycle"], read * budget / cycles)
            close(t["write_B_per_cycle"], write * budget / cycles)
            close(t["conflict_rate"], int(t["conflicts"]) / int(t["words"]))
    status = FAIL if blockers else PASS if t and cycles <= budget else UNKNOWN
    common = dict(
        case_id=cid,
        parent_case_id=source["case_id"],
        step="09" if base else "08" if t else "07",
        **{k: r[k] for k in "run_id M N K precision D P_K M_b N_b K_b TE strategy copies".split()},
        scope="layer",
        target_pct=u,
        dma_eff=dma,
        capacity_KiB=cap,
        port=l["port"],
        evidence="Python时序模拟" if t else "仅解析评估",
        status=status,
    )
    a = dict(
        **common,
        step05_id="" if base else r["case_id"],
        peak=peak,
        P_shape=float(r["shape_roof"]),
        u_mn=1,
        ara_load=load,
        ara_store=store,
        non_dma_limits="|".join(k for k in blockers if k != "dma"),
        u_k=1,
        reuse="AB within block, local VRF",
        array_peak=entry,
        vrf_read=vrf,
        vrf_rw=rw,
        dma_min=req,
        dma_gap=max(0, req - dma),
        spm_KiB=used / 1024,
        spm_read=read,
        spm_write=write,
        u_roof=roof / peak,
        limit=limit,
        blocking_resources="|".join(blockers),
        utilization=util,
        shortfall_pp=max(0, u - util * 100) if t else None,
        cycles=cycles,
        margin_cycles=budget - cycles if t else None,
    )
    b = dict(
        **common,
        layout_id="" if base else l["case_id"],
        banks=banks,
        word_bits=l["word_bits"],
        policy=l["policy"],
        variant=l["variant" if base else "suffix"],
        padding_B=0 if base else l["padding_B"],
        gap_B=0 if base else l["gap_B"],
        bank_max_B=high,
        overflow_B=overflow,
        read_req=read,
        write_req=write,
        total_req=read + write,
        read_sustained=read * budget / cycles if t else None,
        write_sustained=write * budget / cycles if t else None,
        conflict_rate=int(t["conflicts"]) / int(t["words"]) if t else None,
        extra_cycles=t.get("extra_cycles") if t else None,
        deadline_misses=t.get("deadline_misses") if t else None,
        handover=("按时" if t["deadline_misses"] == "0" else "逾期") if t and not base else "待验证",
    )
    return a, b


def collect(folder):
    def config(n):
        return yaml.safe_load((folder / f"0{n}_config.yaml").read_text())

    cfg = config(9)
    cases = config(8)["cases"]
    require(
        cfg["block"] == [64] * 3
        and cfg["targets"] == [80, 100]
        and config(5)["layer"] == [1024] * 3,
        "grid",
    )
    data = index(rows(folder, "09_sensitivity"))
    coverage = list(rows(folder, "09_coverage"))
    require(
        len(coverage) == 28
        and sum(int(r["simulated"]) for r in coverage) == len(data) == 284
        and all(r["uncovered"] == r["failed_roof"] == "0" for r in coverage),
        "09 coverage",
    )
    fixed = [r for r in data.values() if r["scenario"] == "square" and r["axis"] == "base"]
    expected = {(p, d, k) for p, ks in cfg["precisions"].items() for d in cfg["D"] for k in ks}
    require(
        len(fixed) == len(expected) == 32
        and expected
        == {(r["precision"].split("->")[0], int(r["D"]), int(r["P_K"])) for r in fixed},
        "coverage",
    )
    out = []
    for u in cfg["targets"]:
        for r in fixed:
            match(
                r,
                dict(
                    M="1024",
                    N="1024",
                    K="1024",
                    M_b="64",
                    N_b="64",
                    K_b="64",
                    TE="32",
                    strategy="A",
                    copies="222",
                    banks="4",
                    word_bits="128",
                    capacity_KiB="128",
                    port="1RW",
                    dma="8",
                    policy="striped",
                    variant="base",
                ),
                "M N K M_b N_b K_b TE strategy copies banks word_bits capacity_KiB port dma policy variant",
            )
            out.append(pair(r, u))
    times = index(rows(folder, "08_timing"))
    selected = {
        r["label"]: r
        for r in times.values()
        if r["mode"] == "concurrent" and r["no_conflict"] == "False" and r["label"] != "tail"
    }
    require(set(selected) == set(cases) - {"tail"}, "08 coverage")
    layouts = index(
        r for r in rows(folder, "07_layout") if r["case_id"] in set(cases.values()) | {REJECT}
    )
    orgs = index(rows(folder, "06_sram"))
    ids = {l["step05_case_id"] for l in layouts.values()}
    frontier = [r for r in rows(folder, "05_bounds") if r["subset"] == "222"]
    bounds = {
        (int(r["utilization_pct"]), int(r["D"]), int(r["P_K"]), r["kind"], int(r["fixed"])): r
        for r in frontier
    }
    require(len(frontier) == len(bounds) == 128, "bounds")
    ids.update(r["case_id"] for r in frontier if r["case_id"])
    scans = index(r for r in rows(folder, "05_scan") if r["case_id"] in ids)
    for row in frontier:
        if not row["case_id"]:
            require(row["status"] == "no_solution", "missing boundary")
            continue
        ref = scans[row["case_id"]]
        match(row, ref, "D P_K utilization_pct dma_B_per_cycle")
        close(row["spm_KiB"], int(ref["spm_reserved_B"]) / 1024)
        require(ref["copies"] == "222", ref["case_id"])
    profiles = index(rows(folder, "05_profiles"), "profile_id")
    usage = list(rows(folder, "07_bank_usage"))
    dims = "M N K precision D P_K TE strategy M_b N_b K_b"
    for name, t in [*selected.items(), ("reject", None)]:
        l = layouts[cases[name] if t else REJECT]
        org = orgs[l["step06_case_id"]]
        s = scans[l["step05_case_id"]]
        p = profiles[s["profile_id"]]
        match(l, org, dims + " step05_case_id copies dma_eff capacity_KiB banks port word_bits")
        match(l, s, dims + " utilization_pct copies dma_eff spm_reserved_B")
        match(s, p, dims + " utilization_pct")
        banks = [x for x in usage if x["case_id"] == l["case_id"]]
        require(
            len(banks) == int(l["banks"])
            and max(int(x["high_water_B"]) for x in banks) == int(l["max_high_water_B"]),
            name,
        )
        require((l["capacity_ok"] == "True") == bool(t), name)
        if t:
            require(t["layout_id"] == l["case_id"], name)
            match(l, t, dims + " copies dma_eff capacity_KiB banks port word_bits policy suffix")
            ideal = times[t["parent_case_id"]]
            match(t, ideal, "layout_id mode")
            require(
                ideal["no_conflict"] == "True"
                and int(t["cycles"]) - int(ideal["cycles"]) == int(t["extra_cycles"]),
                name,
            )
        out.append(pair(s, int(s["utilization_pct"]), l, p, t))
    a, b = map(list, zip(*out))
    require(index(a).keys() == index(b).keys(), "join")
    return a, b, bounds, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    run = Run(args.run_id, "10")
    paths = inputs(run.results)
    result = collect(run.results)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step10.py")
    sources = paths + [
        ROOT / p
        for p in (
            "experiments/common.py",
            "experiments/plots.py",
            "experiments/step10.py",
            "experiments/step10_report.py",
            "tests/test_step10.py",
        )
    ]
    if run.record["tests"]["exit_code"]:
        run.finish(sources, passed=False)
        raise SystemExit(1)
    config = dict(
        run_id=run.id,
        upstream_steps=list(range(1, 10)),
        scenario="square",
        axis="base",
        targets=[80, 100],
        mode="concurrent",
        primary="two",
        rejected=REJECT,
        bounds_subset="222",
        units=["MAC", "cycle", "B", "KiB", "B/cycle"],
    )
    (run.results / "10_config.yaml").write_text(yaml.safe_dump(config))
    a, b = result[:2]
    write_csv(run.results / "10_summary.csv", a)
    write_csv(run.results / "10_sram.csv", b)
    publish(run, *result)
    run.finish(
        sources,
        passed=True,
        rows_per_table=len(a),
        upstream_files=len(paths),
        square_pass80=sum(x["status"] == PASS for x in a[:32]),
    )
    print(run.manifest)


if __name__ == "__main__":
    main()
