"""Step 02. Read step 01 in place, then evaluate only compute shape and budgets."""

import argparse
import json
import os
from fractions import Fraction
from itertools import product
from pathlib import Path

import yaml

from experiments.common import ROOT, Run, fingerprint, read_csv, write_csv
from models.array import Work, analyze
from models.config import load_config
from models.tiling import Tiling

CONFIG = ROOT / "configs/array.yaml"
PLAN = ROOT / "../../plan/GEMM_Roofline分析计划.md"
NOTE = ROOT / "../../note/Zvt矩阵扩展_spec阅读笔记.md"


def inputs(folder: Path, config: Path):
    manifest, baseline, reference = (
        folder / f"01_{name}" for name in ("manifest.json", "config.yaml", "reference.csv")
    )
    record = json.loads(manifest.read_text(encoding="utf-8"))
    if record["run_id"] != folder.name or record["step"] != "01" or not record["checks"]["passed"]:
        raise ValueError("expected a passing step 01 in the same run")
    for path in (baseline, reference):
        key = f"results/{folder.name}/{path.name}"
        if fingerprint(path) != record["artifact_sha256"][key]:
            raise ValueError(f"changed step 01 input: {key}")
    previous, cases = load_config(baseline)
    cfg = yaml.safe_load(config.read_text(encoding="utf-8"))
    defaults = previous["defaults"]
    inherited = {
        "ara": previous["ara"],
        "units": previous["units"],
        "layout": previous["layout"],
        "buffers": {key: defaults[key] for key in ("copies_A", "copies_B", "copies_C", "extra_B")},
    }
    if cfg.get("inherited", inherited) != inherited:
        raise ValueError("snapshot does not match inherited step 01 parameters")
    cfg["inherited"] = inherited
    if cfg["strategy"] != "A" or cfg["TE"] != defaults["TE"]:
        raise ValueError("expected strategy A and the step 01 TE")
    if cfg["controls"] != {"M": 1, "K": 513, "TE": 16}:
        raise ValueError("expected the three specified M/K/TE controls")
    formats = {"FP16->FP32": 16, "BF16->FP32": 16, "INT8->INT32": 8, "FP32->FP32": 32}
    if cfg["precisions"] != {p: {"SEW": s, "KMAX": 32 // s} for p, s in formats.items()}:
        raise ValueError("expected all four step 02 precisions and corresponding KMAX")
    return cfg, cases, read_csv(reference), [config, manifest, baseline, reference]


def regression(run_id, cases, reference, vlen):
    """Respect step 01's output-block scope, including the single 64x64 sample."""
    refs = {}
    for r in reference:
        key = r["case_id"], r["metric"]
        if (
            r["run_id"] != run_id
            or r["scope"] != "output_block"
            or key in refs
            or Fraction(r["hand"]) != Fraction(r["enumerated"])
            or Fraction(r["delta"])
        ):
            raise ValueError(f"invalid step 01 row {key}")
        refs[key] = Fraction(r["enumerated"])
    rows = []
    for c in cases:
        block = Tiling(c.M_b, c.N_b, c.K, c.M_b, c.N_b, c.K_b, c.TE, c.KMAX, vlen)
        work, _ = analyze(block, c.D, c.P_K)
        target, budget, _ = work.target(c.utilization_pct)
        for metric, value in (
            ("mac", work.mac),
            ("peak_mac_per_cycle", work.peak),
            ("target_mac_per_cycle", target),
            ("budget_cycles", budget),
        ):
            expected = refs[c.case_id, metric]
            rows.append(
                dict(
                    run_id=run_id,
                    case_id=f"reg_{c.case_id}",
                    parent_case_id=c.case_id,
                    scope=c.scope,
                    m=c.M_b,
                    n=c.N_b,
                    K=c.K,
                    metric=metric,
                    step01=float(expected),
                    step02=float(value),
                    delta=float(value - expected),
                )
            )
    return rows


def points(cfg):
    """Yield control/variant identifiers first, with exactly one altered dimension."""
    layer, block = cfg["layer"], cfg["block"]
    vlen = cfg["inherited"]["ara"]["VLEN_bit"]
    for name, spec in cfg["precisions"].items():
        kmax = spec["KMAX"]
        prefix = name.split("->")[0].lower()
        for d, pk in product(cfg["D"], cfg["P_K"]):
            base = f"{prefix}_d{d}_p{pk}"
            point = dict(precision=name, **spec, D=d, P_K=pk)
            params = dict(**layer, **block, TE=cfg["TE"], KMAX=kmax, VLEN_bit=vlen)
            if pk > kmax:
                yield base, f"{prefix}_d{d}_p{kmax}", "pk_gt_kmax", point, Tiling(**params)
                continue
            parent = ""
            if pk != 1:
                parent = f"{prefix}_d{d}_p1"
            elif d != cfg["D"][0]:
                parent = f"{prefix}_d{cfg['D'][0]}_p1"
            yield base, parent, "main", point, Tiling(**params)
            for dim, value in cfg["controls"].items():
                if dim == "TE" and d <= value:
                    continue
                scenario = {"M": "m1", "K": "k513", "TE": "d_gt_te"}[dim]
                yield f"{base}_{scenario}", base, scenario, point, Tiling(**{**params, dim: value})


def counters(w: Work) -> dict:
    return dict(
        mac=w.mac,
        ideal_cycles=w.cycles,
        mn_idle_slots=w.mn_idle,
        k_idle_slots=w.k_idle,
        u_mn=float(w.u_mn),
        u_k=float(w.u_k),
        utilization=float(w.utilization),
    )


def calculate(run_id, cfg):
    rows, shapes = [], []
    for config_id, control, scenario, hw, tile in points(cfg):
        if tile.resident_tiles > 4:
            raise ValueError(f"{config_id}: strategy A requires more than four matrix tiles")
        work, groups = analyze(tile, hw["D"], hw["P_K"])
        common = dict(run_id=run_id, config_id=config_id)
        for (tm, tn, tk), (count, single) in groups.items():
            shapes.append(
                dict(
                    **common,
                    scope="instruction",
                    tm=tm,
                    tn=tn,
                    tk=tk,
                    count=count,
                    **counters(single),
                )
            )
        layer = dict(
            **common,
            scope="layer",
            scenario=scenario,
            **vars(tile),
            precision=hw["precision"],
            SEW=hw["SEW"],
            D=hw["D"],
            P_K=hw["P_K"],
            LMUL=tile.lmul,
            strategy=cfg["strategy"],
            **cfg["inherited"]["buffers"],
            instructions=sum(count for count, _ in groups.values()),
            **counters(work),
            peak_mac_per_cycle=work.peak,
            shape_mac_per_cycle=float(work.p_shape),
        )
        reasons = []
        if work.mn_idle:
            reasons.append(
                "D_gt_TE" if hw["D"] > tile.TE else "M_lt_D" if tile.M < hw["D"] else "MN_tail"
            )
        if work.k_idle:
            reasons.append("P_K_gt_KMAX" if hw["P_K"] > tile.KMAX else "K_tail")
        loss = "+".join(reasons) or "none"
        for pct in cfg["utilization_pct"]:
            target, budget, reachable = work.target(pct)
            rows.append(
                dict(
                    case_id=f"{config_id}_u{pct}",
                    parent_case_id=f"{control}_u{pct}" if control else "",
                    **layer,
                    utilization_pct=pct,
                    target_mac_per_cycle=float(target),
                    budget_cycles=int(budget) if budget.denominator == 1 else float(budget),
                    shape_reachable=reachable,
                    shape_limited=not reachable,
                    loss_reason=loss,
                )
            )
    return rows, shapes


def main() -> int:
    from experiments.step02_report import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="existing round with a passing step 01")
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    run = Run(args.run_id, "02")
    cfg, cases, reference, sources = inputs(run.results, args.config.resolve())
    reg = regression(run.id, cases, reference, cfg["inherited"]["ara"]["VLEN_bit"])
    rows, shapes = calculate(run.id, cfg)
    (run.results / "02_config.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    for name, data in (("array", rows), ("shapes", shapes), ("regression", reg)):
        write_csv(run.results / f"02_{name}.csv", data)
    # Run acceptance tests against the files of this specific round.
    os.environ["ROOFLINE_RUN_ID"] = run.id
    run.test("tests/test_step02.py")
    differences = [(r["parent_case_id"], r["metric"]) for r in reg if r["delta"]]
    passed = not differences and run.record["tests"]["exit_code"] == 0
    render(run, passed)
    sources += [
        ROOT / p
        for p in (
            "models/tiling.py",
            "models/array.py",
            "models/config.py",
            "experiments/step02.py",
            "experiments/step02_report.py",
            "experiments/common.py",
            "tests/test_step02.py",
            "pyproject.toml",
        )
    ]
    run.finish(
        [*sources, PLAN, NOTE],
        passed=passed,
        regression_checks=len(reg),
        mismatches=differences,
        configurations=len({r["config_id"] for r in rows}),
        cases=len(rows),
        shape_groups=len(shapes),
        shape_limited=sum(r["shape_limited"] for r in rows),
    )
    print(run.manifest)
    print(run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
