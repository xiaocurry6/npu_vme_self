"""Step 15. Compare complete, typed hardware and workload configurations."""
import argparse
import csv
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from math import ceil, isclose
import os
import yaml
from experiments.common import ROOT, Run, fingerprint, read_csv
from models import array, feed
from models.tiling import Tiling, resident_registers
from models.layout import candidate_slots
from models.sram import shared_organization
from simulator.engine import fabric_run
from simulator.metrics import fabric_metrics

CONFIG = ROOT / "configs/selection.yaml"
GEOM = "M N K D P_K M_b N_b K_b TE strategy copies precision".split()
HW = "capacity_KiB banks word_bits policy variant".split()
NET = "topology dma ddr burst outstanding latency arb pressure".split()
TYPES = {"FP16->FP32": 2, "BF16->FP32": 2, "INT8->INT32": 4, "FP32->FP32": 1}
UNITS = dict(
    work="MAC",
    time="cycle",
    traffic="B",
    throughput="MAC/cycle",
    bandwidth="B/cycle",
    capacity="KiB",
    bytes_per_KiB=1024,
)


def check(value, msg):
    if not value:
        raise ValueError(msg)


def index(rows):
    data = {}
    for r in rows:
        cid = r["case_id"]
        check(cid and cid not in data, "duplicate or missing id " + cid)
        data[cid] = r
    return data


def match(a, b, fields):
    for k in fields:
        check(k in a and k in b and str(a[k]) == str(b[k]), "mismatch " + k)


def config_key(r):
    return tuple(str(r[k]) for k in GEOM + HW + NET)


def collect(folder):
    cfg = yaml.safe_load(CONFIG.read_text())
    check(
        cfg["run_id"] == folder.name and cfg["units"] == UNITS and cfg["target_pct"] == 80,
        "units/run",
    )
    old = ROOT / "results" / cfg["base_run_id"]
    paths = [CONFIG, ROOT / "../../plan/GEMM_Roofline分析计划.md"]

    def verify(base, step, subset=None):
        mf = base / f"{step}_manifest.json"
        paths.append(mf)
        m = json.loads(mf.read_text())
        check(
            m["checks"]["passed"]
            and m["run_id"] == base.name
            and m["step"] == step
            and m["tests"]["exit_code"] == 0,
            step,
        )
        for name, h in m["artifact_sha256"].items():
            p = ROOT / name
            if subset is not None and p.name not in subset:
                continue
            check(fingerprint(p) == h, p)
            paths.append(p)
        return m["checks"]

    previous = {}
    for step in ("11", "12", "13", "14"):
        previous[step] = verify(folder, step)
    for step, file in (("08", "timing"), ("09", "config"), ("10", "summary")):
        verify(old, step, [step + "_" + file + ".csv", step + "_config.yaml", "09_sensitivity.csv"])

    def prior(name):
        return yaml.safe_load((folder / f"{name}_config.yaml").read_text())

    check(prior("12")["units"] == UNITS, "units")
    for n in (11, 12, 13, 14):
        check(prior(n)["base_run_id"] == old.name, n)
    base = index(read_csv(old / "08_timing.csv"))["two_concurrent_banks"]
    review = index(read_csv(old / "10_summary.csv"))["two_concurrent_banks_u80"]
    match(base, review, GEOM + ["cycles"])
    check(
        int(base["cycles"]) == 9179168
        and base["deadline_misses"] == "4"
        and review["step05_id"] == "s063056",
        "round one",
    )
    layers = yaml.safe_load((old / "09_config.yaml").read_text())["layers"]
    for name, shape in cfg["layers"].items():
        check(shape == layers["spm" if name == "short" else name], name)

    def load(name, fields=None):
        with (folder / f"{name}.csv").open() as f:
            for x in csv.DictReader(f):
                check(x["run_id"] == folder.name, name)
                yield x if not fields else {k: x[k] for k in fields}

    s11 = index(load("11_bandwidth"))
    scan = index(
        load(
            "12_scan",
            GEOM
            + ["case_id", "base_case_id", "order", "keep", "spm_reserved_B", "dma_req", "vlsu_req"],
        )
    )
    s13 = index(load("13_timing"))
    shortlist_ids = {x["parent_case_id"] for x in s13.values()}
    s12 = index(x for x in load("12_shortlist") if x["case_id"] in shortlist_ids)
    layouts = index(load("13_layout"))
    s14 = index(load("14_topologies"))
    arb = index(load("14_arbitration"))
    check(
        len(s11) == previous["11"]["actual"]
        and len(scan) == previous["12"]["scan_rows"]
        and len(s13) == previous["13"]["planned"]
        and len(s14) == previous["14"]["actual"],
        "coverage",
    )
    for x in s13.values():
        match(x, s12[x["parent_case_id"]], GEOM + ["capacity_KiB", "base_case_id", "trace_id"])
        match(x, layouts[x["layout_id"]], HW + GEOM)
    for x in s12.values():
        match(x, scan[x["parent_case_id"]], GEOM + ["keep", "base_case_id"])
        match(
            x,
            s11[x["step11_case_id"]],
            [
                "M",
                "N",
                "K",
                "D",
                "P_K",
                "precision",
                "dma_width_bit",
                "dma_efficiency_pct",
                "vlsu_efficiency_pct",
            ],
        )
    for x in s14.values():
        match(
            x,
            s13[x["step13_case_id"]],
            GEOM + ["banks", "capacity_KiB", "word_bits", "layout_id", "base_case_id"],
        )
        if x["case_id"] in arb:
            match(
                x, arb[x["case_id"]], ["topology", "policy", "pressure", "utilization", "cpu_p99"]
            )
    for step, src in [("13", s13), ("14", s14)]:
        trace = list(load(step + "_trace"))
        check(
            len(trace) == previous[step]["trace_words" if step == "13" else "trace_events"]
            and all(e["case_id"] in src for e in trace),
            "samples",
        )
    check(len(arb) == 36 and len(s12) == len(shortlist_ids), "missing upstream")
    lookup = {
        tuple(r[k] for k in GEOM): r
        for r in scan.values()
        if r["strategy"] == "A" and r["copies"] == "222"
    }
    check(len(lookup) == 1536, "geometry count")
    cfg["upstream"] = previous
    cfg["prior_shapes"] = [
        r["case_id"] for r in read_csv(old / "09_sensitivity.csv") if r["axis"] == "base"
    ]
    return cfg, prior(14), lookup, (s11, s12, s13, s14), paths


def host_addresses(r):
    """Equivalent host address modulo a page. Elide offsets only for aligned full rows."""
    M, N, K, mb, nb, kb = map(int, (r[k] for k in ["M", "N", "K", "M_b", "N_b", "K_b"]))
    size = 4 // r["KMAX"]
    nc, segments = ceil(N / nb), ceil(K / kb)

    def offset(block):
        i, j = divmod(block, nc)
        return i * mb, j * nb

    def addresses(pre, out):
        a = b = c = 0
        if pre is not None:
            block, s = divmod(pre, segments)
            i, j = offset(block)
            a = (s * kb * M + i) * size
            b = (s * kb * N + j) * size
        if out is not None:
            i, j = offset(out)
            c = (i * N + j) * 4
        # When rows are naturally tiled, every block has identical split and beat counts.
        return tuple(
            0
            if 4096 % stride == 0
            and (
                (stride % length == 0 and length % 64 == 0)
                or stride <= 64
                and 64 % stride == 0
                and pos % 64 == 0
            )
            else pos % 4096
            for pos, stride, length in [
                (a, M * size, mb * size),
                (b, N * size, nb * size),
                (c, N * 4, nb * 4),
            ]
        )

    return addresses


def prepare(cfg, tier, scene, block, precision="FP16->FP32"):
    d, pk, width, cap, banks, top = cfg["tiers"][tier]
    M, N, K = cfg["layers"][scene]
    mb, nb, kb, te = block
    kmax = TYPES[precision]
    check(pk <= kmax, "P_K exceeds KMAX")
    size = 4 // kmax
    tile = Tiling(M, N, K, mb, nb, kb, te, kmax, 4096)
    resident_registers(tile, "A")
    work, _ = array.analyze(tile, d, pk)
    mac = work.mac
    target = 0.8 * work.peak
    budget = mac / target
    qin = size * K * (M * ceil(N / nb) + N * ceil(M / mb))
    qout = 4 * M * N
    q = qin + qout
    internal = feed.feed(
        tile.instructions(), d, pk, size, budget, "local", dict(NrLanes=4, ELEN_bit=64)
    )
    vrf = internal["vrf_word_read_B"] + qin
    reserved = 2 * ((mb + nb) * kb * size + mb * nb * 4)
    r = dict(
        tier=tier,
        scene=scene,
        M=M,
        N=N,
        K=K,
        D=d,
        P_K=pk,
        M_b=mb,
        N_b=nb,
        K_b=kb,
        TE=te,
        strategy="A",
        copies="222",
        precision=precision,
        KMAX=kmax,
        capacity_KiB=cap,
        banks=banks,
        word_bits=128,
        port="1RW",
        policy="striped",
        variant="offset" if tier == "B" else "base",
        topology=top,
        dma=width,
        **cfg["shared"],
    )
    r.update(
        mac=mac,
        peak=work.peak,
        P_shape=float(work.p_shape),
        u_mn=float(work.u_mn),
        u_k=float(work.u_k),
        mn_idle=work.mn_idle,
        k_idle=work.k_idle,
        compute=work.cycles,
        spm_reserved_B=reserved,
        matrix_tile_B=16 * te**2,
        R=q,
        ara_B=q,
        dma_in_B=qin,
        dma_out_B=qout,
        dma_min=q / budget,
        vlsu_min=q / budget,
        load_min=qin / budget,
        store_min=qout / budget,
        spm_read_req=q / budget,
        spm_write_req=q / budget,
        spm_total_req=2 * q / budget,
        vrf_read_min=internal["vrf_read_B_per_cycle"],
        vrf_rw_min=vrf / budget,
        array_peak=internal["array_peak_B_per_cycle"],
        entry_req=internal["array_input_B_per_cycle"],
        vrf_roof=mac * 256 / vrf,
        array_roof=mac * internal["array_peak_B_per_cycle"] / internal["array_input_B"],
        spm_roof=mac * 16 * banks / (2 * q),
    )
    return r


def validate(r):
    check(r["cycles"] > 0 and r["mac"] == r["M"] * r["N"] * r["K"], "work")
    check(
        isclose(r["mac"] / r["cycles"], r["mac_per_cycle"])
        and isclose(r["utilization"] * r["peak"], r["mac_per_cycle"]),
        "units",
    )
    check(r["mac_per_cycle"] <= r["roof"] + 1e-8 and r["roof"] <= r["peak"] + 1e-8, "roof")
    check(r["high_water_B"] <= r["capacity_KiB"] * 1024 / r["banks"], "bank overflow")
    check(
        r["dma_payload_B"] == r["vlsu_B"] == r["R"] == r["spm_B"] // 2
        and r["outstanding_end"] == 0,
        "drain",
    )


def evaluate(job):
    net, r = job
    org = shared_organization(r["capacity_KiB"], r["banks"], r["word_bits"])
    slots, banks = candidate_slots(r, org, r["policy"], r["variant"])
    high = max(x["high_water_B"] for x in banks)
    check(high <= org.bank_B, "bank capacity")
    opts = dict(net, **{k: r[k] for k in NET})
    opts["policy"] = r["arb"]
    offsets = host_addresses(r)

    def run(ideal):
        return fabric_run(dict(opts, ideal_banks=ideal), r, slots, "gemm", host_offsets=offsets)

    s, h, _ = run(False)
    met = fabric_metrics(s, h, r, "gemm", opts)
    check(
        s["dma_R_bytes"] == r["dma_in_B"] and s["dma_W_bytes"] == r["dma_out_B"], "DMA directions"
    )
    ideal = run(True)[0]["cycles"] if s["bank_conflicts"] else s["cycles"]
    roofs = dict(
        shape=r["P_shape"],
        vlsu=16 * r["mac"] / r["R"],
        dma=met["dma_direction_roof"] * r["mac"] / r["dma_in_B"],
        ddr=min(opts["controller_B"], r["ddr"] // 8) * r["mac"] / met["ddr_B"],
        spm=r["spm_roof"],
        vrf=r["vrf_roof"],
        array=r["array_roof"],
        path=met["P_roof"],
    )
    bound = min(roofs.values())
    limiter = "|".join(k for k, v in roofs.items() if isclose(v, bound) and k != "path") or "path"
    need = 0.8 * r["peak"]
    gap = max(0, need - met["mac_per_cycle"])
    if r["P_shape"] < need:
        reason = "shape"
    elif r["vlsu_min"] > 16:
        reason = "VLSU"
    elif bound < need:
        reason = limiter
    else:
        reason = "compute" if s["compute"] >= 0.95 * s["cycles"] else "schedule"
    result = {
        k: met[k]
        for k in "cycles mac_per_cycle utilization dma_payload_B dma_rate vlsu_B vlsu_rate cpu_mean cpu_p95 cpu_p99 cpu_max_wait deadline_misses max_late bank_wait vlsu_wait max_channel max_occupancy outstanding_end spm_B ddr_B dma_DDR dma_SPM vlsu_SPM xbar_bit vlsu_bit".split()
    }
    result.update(
        high_water_B=high,
        bank_bytes="|".join(str(x["high_water_B"]) for x in banks),
        spm_read_rate=r["R"] / s["cycles"],
        spm_write_rate=r["R"] / s["cycles"],
        extra_cycles=s["cycles"] - ideal,
        conflict_rate=s["bank_conflicts"] / s["words"],
        roof=bound,
        u_roof=bound / r["peak"],
        limit=limiter,
        bottleneck=reason,
        gap_MAC=gap,
        gap_pp=100 * gap / r["peak"],
        vlsu_gap=max(0, r["vlsu_min"] - 16),
        hard_deadlines=not s["misses"],
        status="时序达标" if gap == 0 else "未达标",
        phase_overhead=s["cycles"] - s["compute"] - s["vlsu_wait"],
        short_bursts=s["short_bursts"],
    )
    validate(r | result)
    return result


START = ("B", "M1", "M2", "M3", "M4", "H1", "H2")


def jobs(cfg, scan, history):
    s11, s12, s13, s14 = history
    rows = []

    def add(tier, scene, bi, prec="FP16->FP32", ref=None):
        r = prepare(cfg, tier, scene, cfg["blocks"][bi], prec)
        if r["spm_reserved_B"] > r["capacity_KiB"] * 1024:
            return
        r.update(
            run_id=cfg["run_id"],
            base_run_id=cfg["base_run_id"],
            scope="layer",
            case_id=f"{tier}_{scene}_{bi}_{prec[:4]}",
            block_index=bi,
            group="reference"
            if ref
            else "array_control"
            if tier == "C2"
            else "precision"
            if prec != cfg["precision"]
            else "fixed"
            if not bi
            else "search",
            parent_case_id=f"{tier}_{scene}_0_FP16" if bi and not ref else "",
            base_case_id="",
            step11_id="",
            step12_scan="",
            step12_id="",
            step13_id="",
            step14_id="",
        )
        prev = scan.get(tuple(str(r[k]) for k in GEOM))
        if prev:
            check(
                int(prev["spm_reserved_B"]) == r["spm_reserved_B"]
                and isclose(float(prev["dma_req"]), r["dma_min"]),
                prev["case_id"],
            )
            r.update(base_case_id=prev["base_case_id"], step12_scan=prev["case_id"])
        if not prev:
            label = "spm" if scene == "short" else scene
            r["base_case_id"] = f"{label}_{prec.split('->')[0]}_{r['D']}_{r['P_K']}"
            check(r["base_case_id"] in cfg["prior_shapes"], r["base_case_id"])
        if ref:
            x = s14[ref]
            t = s13[x["step13_case_id"]]
            j = s12[t["parent_case_id"]]
            match(r, t, GEOM + HW)
            match(r, dict(x, arb=x["policy"]), NET)
            check(
                r["step12_scan"] == j["parent_case_id"] and int(t["dma_beat_B"]) * 8 == r["dma"],
                ref,
            )
            r.update(
                step11_id=j["step11_case_id"],
                step12_id=j["case_id"],
                step13_id=t["case_id"],
                step14_id=ref,
            )
        rows.append(r)

    for tier in START:
        for scene in cfg["layers"]:
            for bi in range(len(cfg["blocks"])):
                add(tier, scene, bi)
    add("R", "square", 0, ref="x016")
    add("F", "short", 3, ref="x023")
    add("C2", "square", 0)
    for tier in ("B", "M3", "H1"):
        for prec in TYPES:
            if prec != cfg["precision"] and cfg["tiers"][tier][1] <= TYPES[prec]:
                add(tier, "square", 0, prec)
    index(rows)
    check(len({config_key(r) for r in rows}) == len(rows), "duplicate physical setup")
    return rows


def rank(r):
    return (
        r["status"] == "时序达标",
        r["mac_per_cycle"],
        -r["cpu_p99"],
        -r["matrix_tile_B"],
        -r["spm_reserved_B"],
    )


def annotate(rows, history):
    idx = index(rows)
    for r in rows:
        if r["step14_id"]:
            x = history[-1][r["step14_id"]]
            for k in ("cycles", "deadline_misses", "cpu_p95", "cpu_p99", "dma_payload_B", "vlsu_B"):
                check(int(x[k]) == r[k], (k, x[k], r[k]))
        validate(r)
        r["best"] = False
        if r["parent_case_id"]:
            check(r["parent_case_id"] in idx, "missing parent")
    for scene in {r["scene"] for r in rows}:
        for tier in START:
            group = [
                r
                for r in rows
                if r["tier"] == tier and r["scene"] == scene and r["group"] in ("fixed", "search")
            ]
            check(sum(r["group"] == "fixed" for r in group) == 1, "missing fixed")
            max(group, key=rank)["best"] = True
        for r in rows:
            if r["scene"] != scene or r["group"] not in ("fixed", "search"):
                continue
            baseline = next(
                x
                for x in rows
                if x["scene"] == scene
                and x["tier"] == "B"
                and (x["best"] if r["group"] == "search" else x["group"] == "fixed")
            )
            r["speedup_vs_B"] = r["mac_per_cycle"] / baseline["mac_per_cycle"]
            r["cpu_p99_delta"] = r["cpu_p99"] - baseline["cpu_p99"]
    return rows


def timing_key(r):
    # All placements use global striping. Increasing depth changes no physical
    # address for the same geometry. Capacity feasibility is checked separately.
    check(r["policy"] == "striped" and r["spm_reserved_B"] <= r["capacity_KiB"] * 1024, "capacity")
    return tuple(str(r[k]) for k in GEOM + HW + NET if k != "capacity_KiB")


def compute(net, rows, workers):
    selected = {timing_key(r): r for r in rows}
    order = sorted(selected, key=lambda k: (selected[k]["scene"] != "edge", -selected[k]["K_b"]))
    results = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i, (key, data) in enumerate(
            zip(order, pool.map(evaluate, [(net, selected[k]) for k in order])), 1
        ):
            results[key] = data
            if i % 12 == 0:
                print(i, "/", len(order), flush=True)
    for r in rows:
        r.update(results[timing_key(r)])
    return len(order)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    cfg, net, lookup, history, paths = collect(ROOT / "results" / args.run_id)
    rows = jobs(cfg, lookup, history)
    os.environ["ROOFLINE_RUN_ID"] = args.run_id
    paths.extend(
        ROOT / k
        for k in (
            "experiments/common.py",
            "experiments/step15.py",
            "tests/test_step15.py",
            "models/layout.py",
            "models/sram.py",
            "models/interconnect.py",
            "models/array.py",
            "models/feed.py",
            "models/tiling.py",
            "simulator/requests.py",
            "simulator/banks.py",
            "simulator/engine.py",
            "simulator/axi.py",
            "simulator/arbitration.py",
            "simulator/metrics.py",
        )
    )
    run = Run(args.run_id, "15")
    run.test("tests/test_step15.py")
    if run.record["tests"]["exit_code"]:
        run.finish(paths, passed=False)
        raise SystemExit(1)
    simulated = compute(net, rows, args.workers)
    annotate(rows, history)
    from experiments.step15_report import publish

    paths.extend([ROOT / "experiments/step15_report.py", ROOT / "experiments/plots.py"])
    cfg.pop("prior_shapes")
    (run.results / "15_config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    checks = publish(run, cfg, rows, history)
    run.finish(paths, passed=True, simulated_unique=simulated, **checks)
    print(checks, simulated)


if __name__ == "__main__":
    main()
