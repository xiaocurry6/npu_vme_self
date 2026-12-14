"""Step 03. Link DMA payloads and logical buffer lifetimes to validated compute budgets."""

import argparse
import json
import os
from collections import defaultdict
from fractions import Fraction
from itertools import product
from pathlib import Path

import yaml

from experiments.common import ROOT, Run, fingerprint, read_csv, write_csv
from models.array import analyze
from models.config import load_config
from models.dma import Plan, closed_form, demand, generate, totals
from models.tiling import Tiling
from models.working_set import working_set

CONFIG = ROOT / "configs/dma.yaml"


def inputs(folder: Path, config: Path):
    files = [config]
    for step, names in (
        ("01", ("config.yaml", "reference.csv")),
        ("02", ("config.yaml", "array.csv", "shapes.csv")),
    ):
        manifest = folder / f"{step}_manifest.json"
        record = json.loads(manifest.read_text(encoding="utf-8"))
        if (
            record["run_id"] != folder.name
            or record["step"] != step
            or not record["checks"]["passed"]
        ):
            raise ValueError(f"missing passing step {step} in this run")
        if step == "02":
            for path in files[1:]:
                if record["input_sha256"][f"results/{folder.name}/{path.name}"] != fingerprint(
                    path
                ):
                    raise ValueError(f"step 02 used different step 01 input: {path.name}")
        files.append(manifest)
        for name in names:
            path = folder / f"{step}_{name}"
            if fingerprint(path) != record["artifact_sha256"][f"results/{folder.name}/{path.name}"]:
                raise ValueError(f"changed input: {path.name}")
            files.append(path)
    prev, cases = load_config(folder / "01_config.yaml")
    base = prev["defaults"]
    array = yaml.safe_load((folder / "02_config.yaml").read_text(encoding="utf-8"))
    cfg = yaml.safe_load(config.read_text(encoding="utf-8"))
    if cfg["precision"] != base["precision"] or cfg["block"] != [64, 64, 64]:
        raise ValueError("step 03 requires FP16 and 64x64x64 blocking")
    inherited = dict(
        ara=prev["ara"],
        layout=prev["layout"],
        units=prev["units"],
        layer=array["layer"],
        TE=array["TE"],
        KMAX=base["KMAX"],
        input_B=base["input_B"],
        output_B=base["output_B"],
        buffers=array["inherited"]["buffers"],
        main=dict(
            strategy=array["strategy"],
            order="MN",
            keep="none",
            D=array["D"],
            P_K=[p for p in array["P_K"] if p <= base["KMAX"]],
            utilization_pct=array["utilization_pct"],
        ),
        small=dict(D=base["D"], P_K=2, utilization_pct=base["utilization_pct"]),
    )
    logical_model = dict(
        group_tiles_C=[2, 2],
        input_prefetch_segments=1,
        C_release="after_next_block_final_segment",
        last_C_drain_segments=1,
        interval="[alloc_epoch, release_epoch)",
    )
    if cfg.get("inherited", inherited) != inherited:
        raise ValueError("step 03 snapshot differs from upstream configuration")
    if cfg.get("logical_model", logical_model) != logical_model:
        raise ValueError("incompatible lifetime assumptions")
    cfg["logical_model"] = logical_model
    cfg["inherited"] = inherited
    reference = read_csv(folder / "01_reference.csv")
    arrays = [
        r
        for r in read_csv(folder / "02_array.csv")
        if r["scenario"] == "main" and r["precision"] == cfg["precision"]
    ]
    shapes = read_csv(folder / "02_shapes.csv")
    if any(r["run_id"] != folder.name for r in reference + arrays + shapes):
        raise ValueError("inconsistent run_id in raw data")
    return cfg, cases, reference, arrays, shapes, files


def regress(run_id, cfg, cases, reference):
    refs = {(r["case_id"], r["metric"]): Fraction(r["enumerated"]) for r in reference}
    rows = []
    for c in cases:
        tile = Tiling(
            c.M_b,
            c.N_b,
            c.K,
            c.M_b,
            c.N_b,
            c.K_b,
            c.TE,
            c.KMAX,
            cfg["inherited"]["ara"]["VLEN_bit"],
        )
        moves, _ = generate(Plan(tile, c.strategy))
        traffic = totals(moves)
        _, ws = working_set(moves)
        budget = refs[c.case_id, "budget_cycles"]
        metrics = {
            **traffic,
            "spm_reserved_B": ws["spm_reserved_B"],
            "dma_B_per_cycle": traffic["dma_B"] / budget,
        }
        for metric in ("dma_in_B", "dma_out_B", "dma_B", "spm_reserved_B", "dma_B_per_cycle"):
            expected = refs[c.case_id, metric]
            rows.append(
                dict(
                    run_id=run_id,
                    case_id=f"reg_{c.case_id}",
                    parent_case_id=c.case_id,
                    scope="output_block",
                    metric=metric,
                    step01=float(expected),
                    step03=float(metrics[metric]),
                    delta=float(metrics[metric] - expected),
                )
            )
    return rows


def plans(cfg):
    p = cfg["inherited"]

    def make(layer, block, policy):
        t = Tiling(*layer, *block, p["TE"], p["KMAX"], p["ara"]["VLEN_bit"])
        return Plan(
            t, policy["strategy"], policy["order"], policy["keep"], p["input_B"], p["output_B"]
        )

    yield "main", "", "main", make([p["layer"][k] for k in "MNK"], cfg["block"], p["main"])
    for group, spec in cfg["controls"].items():
        for v in spec["variants"]:
            yield v["id"], v.get("parent", ""), group, make(spec["layer"], spec["block"], v)


def verify_budget(prior, shapes, groups, work, budget):
    # Compare exact instruction multiplicities as well as the whole-layer cycle count.
    old = {
        (int(r["tm"]), int(r["tn"]), int(r["tk"])): int(r["count"])
        for r in shapes
        if r["config_id"] == prior["config_id"]
    }
    if (
        old != {k: v[0] for k, v in groups.items()}
        or int(prior["mac"]) != work.mac
        or int(prior["ideal_cycles"]) != work.cycles
        or int(prior["peak_mac_per_cycle"]) != work.peak
        or Fraction(prior["budget_cycles"]) != budget
        or prior["shape_reachable"] != "True"
    ):
        raise ValueError(f"64-block computation differs from {prior['case_id']}")


def calculate(run_id, cfg, cases, reference, arrays, shapes):
    data = {name: [] for name in ("dma", "events", "segments", "buffers", "blocks")}
    data["regression"] = regress(run_id, cfg, cases, reference)
    p = cfg["inherited"]
    copies = tuple(p["buffers"][f"copies_{name}"] for name in "ABC")
    main = p["main"]
    upstream = {(int(r["D"]), int(r["P_K"]), int(r["utilization_pct"])): r for r in arrays}
    targets = list(product(main["D"], main["P_K"], main["utilization_pct"]))
    if len(arrays) != len(targets) or set(upstream) != set(targets):
        raise ValueError("incomplete FP16 budget table")
    small = p["small"]
    for trace, parent, scenario, plan in plans(cfg):
        moves, segments = generate(plan)
        buffers, ws = working_set(moves, copies)
        traffic = totals(moves)
        baseline = closed_form(plan)
        by_block = defaultdict(list)
        for move in moves:
            by_block[move["block_id"]].append(move)
        if plan.keep == "none" and plan.strategy != "C" and traffic["dma_B"] != baseline:
            raise ArithmeticError("independent-block DMA volume differs from §4.2")
        ids = dict(run_id=run_id, trace_id=trace)
        # Timing-independent traces are shared by all 16 main target records.
        for name, entries in (("events", moves), ("segments", segments), ("buffers", buffers)):
            data[name].extend({**ids, **r} for r in entries)
        params = dict(
            **ids,
            scope="layer",
            scenario=scenario,
            precision=cfg["precision"],
            **vars(plan.tile),
            strategy=plan.strategy,
            order=plan.order,
            keep=plan.keep,
            input_B=plan.input_B,
            output_B=plan.output_B,
            **p["buffers"],
        )
        points = (
            targets if trace == "main" else [(small["D"], small["P_K"], small["utilization_pct"])]
        )
        for d, pk, pct in points:
            work, groups = analyze(plan.tile, d, pk)
            rate, budget, reachable = work.target(pct)
            if not reachable or sum(s["mac"] for s in segments) != work.mac:
                raise ArithmeticError("invalid compute budget or incomplete traversal")
            prior_id = ""
            if trace == "main":
                prior = upstream[d, pk, pct]
                verify_budget(prior, shapes, groups, work, budget)
                prior_id = prior["case_id"]
                case = "dma_" + prior_id
                parent = "dma_" + prior["parent_case_id"] if prior["parent_case_id"] else ""
            else:
                case = trace
            data["dma"].append(
                dict(
                    case_id=case,
                    parent_case_id=parent,
                    step02_case_id=prior_id,
                    **params,
                    D=d,
                    P_K=pk,
                    utilization_pct=pct,
                    peak_mac_per_cycle=work.peak,
                    target_mac_per_cycle=float(rate),
                    mac=work.mac,
                    ideal_cycles=work.cycles,
                    budget_cycles=int(budget) if budget.denominator == 1 else float(budget),
                    blocks=len(by_block),
                    segments=len(segments),
                    **traffic,
                    independent_B=baseline,
                    dma_delta_B=traffic["dma_B"] - baseline,
                    mac_per_B=work.mac / traffic["dma_B"],
                    **demand(traffic, budget),
                    **ws,
                )
            )
            for block, events in by_block.items():
                c = events[-1]
                f = c["rows"] * c["cols"] * plan.tile.K
                block_budget = f / rate
                q = totals(events)
                data["blocks"].append(
                    dict(
                        **ids,
                        case_id=case,
                        scope="output_block",
                        block_id=block,
                        m0=c["row0"],
                        n0=c["col0"],
                        m=c["rows"],
                        n=c["cols"],
                        K=plan.tile.K,
                        mac=f,
                        budget_cycles=float(block_budget),
                        **q,
                        **demand(q, block_budget),
                    )
                )
    return data


def main():
    from experiments.step03_report import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    run = Run(args.run_id, "03")
    cfg, *upstream, sources = inputs(run.results, args.config.resolve())
    data = calculate(run.id, cfg, *upstream)
    (run.results / "03_config.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    for name, rows in data.items():
        write_csv(run.results / f"03_{name}.csv", rows)
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step03.py")
    mismatches = [(r["parent_case_id"], r["metric"]) for r in data["regression"] if r["delta"]]
    passed = not mismatches and run.record["tests"]["exit_code"] == 0
    render(run, passed)
    sources.extend(
        ROOT / name
        for name in (
            "models/config.py",
            "models/array.py",
            "models/tiling.py",
            "models/dma.py",
            "models/working_set.py",
            "experiments/common.py",
            "experiments/step03.py",
            "experiments/step03_report.py",
            "tests/test_step03.py",
            "pyproject.toml",
            "../../plan/GEMM_Roofline分析计划.md",
            "../../plan/NPU_DMA设计要点.md",
        )
    )
    run.finish(
        sources,
        passed=passed,
        rows={k: len(v) for k, v in data.items()},
        budgets_checked=sum(bool(r["step02_case_id"]) for r in data["dma"]),
        mismatches=mismatches,
    )
    print(run.manifest)
    print(run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
