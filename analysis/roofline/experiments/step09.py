"""Step 09: boundary workloads and controlled sensitivities."""
import argparse, os, json
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
from collections import Counter
import yaml
from experiments.common import ROOT, Run, fingerprint, read_csv, write_csv
from models import array, dma, feed, layout
from models.tiling import Tiling
from simulator.sensitivity import simulate

CONFIG = ROOT / "configs/scenarios.yaml"


def inputs(folder, path):
    cfg = yaml.safe_load(path.read_text())
    sources = [path]
    raw = {}
    for i in range(2, 9):
        mf = folder / f"{i:02}_manifest.json"
        rec = json.loads(mf.read_text())
        if rec["run_id"] != folder.name or not rec["checks"]["passed"]:
            raise ValueError(mf)
        sources.append(mf)
        for name in ["config.yaml"] + (["timing.csv"] if i == 8 else []):
            p = folder / f"{i:02}_{name}"
            if fingerprint(p) != rec["artifact_sha256"][f"results/{folder.name}/{p.name}"]:
                raise ValueError(p)
            sources.append(p)
            if name == "config.yaml":
                raw[i] = yaml.safe_load(p.read_text())
            else:
                raw["timing"] = read_csv(p)
    cfg.update(
        run_id=folder.name,
        rtl=raw[4]["rtl"],
        variants=raw[7]["variants"],
        inherited=raw[8]["assumptions"],
        formats=raw[2]["precisions"],
    )
    if not (
        cfg["block"] == raw[3]["block"] == [64] * 3
        and cfg["TE"] == 32
        and cfg["copies"] == "222"
        and cfg["strategy"] == "A"
        and cfg["port"] == "1RW"
        and cfg["word_bits"] == 128
        and cfg["banks"] == 4
        and raw[6]["assumptions"]["byte_write_enable"]
        and raw[5]["layer"] == cfg["layers"]["square"]
    ):
        raise ValueError("unexpected mapping")
    return cfg, raw["timing"], sources


def plan(cfg):
    for name in cfg["layers"]:
        for fmt, pkset in cfg["precisions"].items():
            for d in cfg["D"]:
                for pk in pkset:
                    base = f"{name}_{fmt}_{d}_{pk}"
                    yield (base, "", name, fmt, d, pk, "base", cfg["default"])
                    if (fmt, d, pk) == ("FP16", 8, 2) and name in cfg["sensitivity_layers"]:
                        for axis, values in cfg["sensitivity"].items():
                            for value in values:
                                yield (
                                    f"{base}_{axis}_{value}",
                                    base,
                                    name,
                                    fmt,
                                    d,
                                    pk,
                                    axis,
                                    dict(cfg["default"], **{axis: value}),
                                )


def placement(cfg, s, opt, kb=64, banks=4, capacity=128, word=16):
    shapes = {t + str(i): (64, 256) if t == "C" else (kb, 64 * s) for t in "ABC" for i in range(2)}
    v = next(v for v in cfg["variants"] if v["suffix"] == opt["variant"])
    slots = layout.place(
        shapes, banks, capacity * 1024 // banks // word, word, opt["policy"], v, "ACB"
    )
    usage = layout.footprints(slots, {tuple(slots): 0}, banks)
    if any(x["overflow_B"] for x in usage):
        raise ArithmeticError("capacity")
    return slots, usage


def point(args):
    cfg, spec = args
    cid, parent, name, fmt, d, pk, axis, opt = spec
    layer = cfg["layers"][name]
    precision = fmt + ("->INT32" if fmt == "INT8" else "->FP32")
    params = cfg["formats"][precision]
    s = params["SEW"] // 8
    kmax = params["KMAX"]
    tile = Tiling(*layer, *cfg["block"], 32, kmax, 4096)
    work, groups = array.analyze(tile, d, pk)
    volume = dma.closed_form(dma.Plan(tile, input_B=s))
    out = layer[0] * layer[1] * 4
    ab = volume - out
    internal = feed.feed(tile.instructions(), d, pk, s, work.cycles, "local", cfg["rtl"])
    slots, usage = placement(cfg, s, opt, capacity=cfg["capacity_KiB"])
    stat = simulate(layer, 64, slots, s, d, pk, opt)
    t = stat["cycles"]
    if stat["compute"] != work.cycles or stat["R"] != volume or stat["W"] != volume:
        raise ArithmeticError(f"{cid}: volume or instruction count")
    # Layer rates, including startup, partial beats, final stores and drain.
    roofs = dict(
        shape=float(work.p_shape),
        dma=work.mac * opt["dma"] / volume,
        ara=work.mac * 16 / volume,
        spm=work.mac * 64 / (2 * volume),
        vrf=work.mac * 256 / (ab + internal["vrf_word_read_B"]),
        array=work.mac * internal["array_peak_B_per_cycle"] / internal["array_input_B"],
        bank=work.mac / stat["port_lb"],
    )
    roof = min(roofs.values())
    rate = work.mac / t
    return dict(
        run_id=cfg["run_id"],
        case_id=cid,
        parent_case_id=parent,
        scope="layer",
        scenario=name,
        M=layer[0],
        N=layer[1],
        K=layer[2],
        precision=precision,
        D=d,
        P_K=pk,
        KMAX=kmax,
        TE=32,
        M_b=64,
        N_b=64,
        K_b=64,
        strategy="A",
        copies="222",
        banks=4,
        word_bits=128,
        port="1RW",
        capacity_KiB=cfg["capacity_KiB"],
        bank_max_B=max(x["high_water_B"] for x in usage),
        axis=axis,
        **opt,
        mac=work.mac,
        peak=work.peak,
        ideal_cycles=work.cycles,
        u_mn=float(work.u_mn),
        u_k=float(work.u_k),
        mn_idle=work.mn_idle,
        k_idle=work.k_idle,
        last_tk=(layer[2] - 1) % kmax + 1,
        dma_B=volume,
        ara_load_B=ab,
        ara_store_B=out,
        spm_read_B=stat["R"],
        spm_write_B=stat["W"],
        vrf_read_B=internal["vrf_read_B"],
        array_input_B=internal["array_input_B"],
        dma_req80=volume * work.peak * 0.8 / work.mac,
        dma_req100=volume * work.peak / work.mac,
        **{k + "_roof": v for k, v in roofs.items()},
        roof=roof,
        limit="|".join(k for k, v in roofs.items() if v == roof),
        cycles=t,
        words=stat["words"],
        short_beats=stat["short_beats"],
        conflicts=stat["conflicts"],
        input_wait=stat["input_wait"],
        queue_hold=stat["queue_hold"],
        mac_per_cycle=rate,
        utilization=rate / work.peak,
        headroom=roof - rate,
        pass80=work.mac * 5 >= t * work.peak * 4,
        pass100=work.mac >= t * work.peak,
        violation=rate > roof + 1e-10,
    )


def calculate(cfg):
    specs = list(plan(cfg))
    with ProcessPoolExecutor(max_workers=6) as pool:
        return list(pool.map(point, ((cfg, s) for s in specs)))


def coverage(cfg, rows):
    result = []
    for name in cfg["layers"]:
        for fmt in cfg["precisions"]:
            expected = [s[0] for s in plan(cfg) if s[2:4] == (name, fmt)]
            got = [r for r in rows if r["case_id"] in expected]
            result.append(
                dict(
                    run_id=cfg["run_id"],
                    scenario=name,
                    precision=fmt,
                    planned=len(expected),
                    analytical=len(got),
                    simulated=len(got),
                    uncovered=len(expected) - len(got),
                    failed_roof=sum(r["violation"] for r in got),
                    met80=sum(r["pass80"] for r in got),
                    met100=sum(r["pass100"] for r in got),
                )
            )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    run = Run(args.run_id, "09")
    cfg, _, sources = inputs(run.results, args.config.resolve())
    rows = calculate(cfg)
    index = {r["case_id"]: r for r in rows}
    for r in rows:
        ref = index.get(r["parent_case_id"], r)
        r["delta_cycles"] = r["cycles"] - ref["cycles"]
        r["speedup"] = ref["cycles"] / r["cycles"]
    cov = coverage(cfg, rows)
    (run.results / "09_config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    write_csv(run.results / "09_sensitivity.csv", rows)
    write_csv(run.results / "09_coverage.csv", cov)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step09.py")
    passed = run.record["tests"]["exit_code"] == 0 and not any(r["violation"] for r in rows)
    from experiments.plots import render

    render(run, cfg, rows, passed)
    sources.extend(
        ROOT / p
        for p in (
            "models/layout.py",
            "models/array.py",
            "models/dma.py",
            "models/tiling.py",
            "models/feed.py",
            "simulator/requests.py",
            "simulator/banks.py",
            "simulator/engine.py",
            "simulator/sensitivity.py",
            "experiments/common.py",
            "experiments/step09.py",
            "experiments/plots.py",
            "tests/test_step09.py",
            "../../plan/GEMM_Roofline分析计划.md",
            "pyproject.toml",
        )
    )
    run.finish(
        sources,
        passed=passed,
        rows=len(rows),
        coverage=len(cov),
        violations=sum(r["violation"] for r in rows),
    )
    print(run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
