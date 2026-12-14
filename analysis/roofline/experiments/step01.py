"""Build the step 01 regression data, chart and handover report."""

import argparse
import shutil
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from string import Template

from experiments.common import ROOT, Run, read_csv, write_csv
from models.config import Case, load_config, metric_unit
from tests.reference_cases import enumerate_segments, summarize

BASELINE = ROOT / "configs/baseline.yaml"
HAND = ROOT / "tests/hand_step01.csv"
TEMPLATE = ROOT / "experiments/step01_report.md"
MATERIAL = [
    ROOT / "../../plan/GEMM_Roofline分析计划.md",
    ROOT / "../../plan/单Tile_NPU设计规划.md",
    ROOT / "../../plan/NPU_DMA设计要点.md",
    ROOT / "../../note/Zvt矩阵扩展_spec阅读笔记.md",
]


def compare(run_id: str, cases: list[Case], hand_rows: list[dict]) -> tuple[list, list]:
    hand = {row["case_id"]: row for row in hand_rows}
    if len(hand_rows) != len(hand) or hand.keys() != {c.case_id for c in cases}:
        raise ValueError("missing, duplicate or unknown hand case")
    raw, comparisons = [], []
    for case in cases:
        segments = enumerate_segments(case)
        raw.extend(
            dict(run_id=run_id, parent_case_id=case.parent_case_id, **row) for row in segments
        )
        values = summarize(case, segments)
        expected = hand[case.case_id]
        if expected.keys() != values.keys() | {"case_id"}:
            raise ValueError("hand metrics do not match the enumerated metrics")
        for metric, value in values.items():
            ref = Decimal(expected[metric])
            comparisons.append(
                dict(
                    run_id=run_id,
                    **asdict(case),
                    metric=metric,
                    unit=metric_unit(metric),
                    hand=ref,
                    enumerated=value,
                    delta=Decimal(value) - ref,
                )
            )
    return raw, comparisons


def plot(rows: list[dict], path: Path) -> None:
    """Draw each pair from the saved reference CSV, with units local to each panel."""
    from matplotlib.figure import Figure

    data = {(r["case_id"], r["metric"]): float(r["enumerated"]) for r in rows}
    fig = Figure(figsize=(12, 4.3), facecolor="white")
    axes = fig.subplots(1, 3)
    fig.subplots_adjust(left=0.065, right=0.985, bottom=0.18, top=0.72, wspace=0.36)
    fig.suptitle(
        "FP16 → FP32   /   8 × 8 array   /   TE = Kb = 32   /   80% target",
        fontsize=14,
        weight="bold",
        y=0.96,
        color="#132f45",
    )
    panels = [
        (
            "32 × 32 × 32   ·   DMA demand",
            ["pk1", "pk2"],
            ["dma_B_per_cycle"],
            ["DMA"],
            "B/cycle",
            [
                f"P_K={pk}  ({data[c, 'budget_cycles']:g} cycles)"
                for pk, c in enumerate(["pk1", "pk2"], 1)
            ],
        ),
        (
            "32 × 32 × 64   ·   partial sums",
            ["seg_a", "seg_b"],
            ["dma_B", "spm_read_B", "spm_write_B"],
            ["DMA", "SPM read", "SPM write"],
            "KiB",
            ["A  resident", "B  spill"],
        ),
        (
            "64 × 64 × 256   ·   input loads",
            ["reuse", "reload"],
            ["dma_B", "spm_read_B", "spm_write_B"],
            ["DMA", "SPM read", "SPM write"],
            "KiB",
            ["Load once", "Load twice"],
        ),
    ]
    for ax, (title, pair, metrics, ticks, units, labels) in zip(axes, panels):
        ax.set_title(title, fontsize=11, pad=14, weight="bold", color="#132f45")
        ax.set_ylabel(units)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#deeaee")
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=6, labelsize=9, colors="#284555")
        for idx, name in enumerate(pair):
            heights = [data[name, metric] / (1024 if units == "KiB" else 1) for metric in metrics]
            bars = ax.bar(
                [i + (idx - 0.5) * 0.38 for i in range(len(metrics))],
                heights,
                width=0.34,
                color=("#196787", "#d4652b")[idx],
                label=labels[idx],
            )
            ax.bar_label(bars, fmt="%g", padding=3, weight="bold", fontsize=10)
        ax.set_xticks(range(len(metrics)), ticks)
        ax.margins(y=0.18, x=0.12)
        ax.legend(
            loc="upper center",
            bbox_to_anchor=(0.5, -0.14),
            ncol=2,
            frameon=False,
            fontsize=8.5,
            handlelength=1,
            handletextpad=0.5,
            columnspacing=1,
        )
    fig.savefig(path, dpi=160)


def report(run: Run, rows: list[dict], passed: bool) -> None:
    order = ["pk1", "pk2", "seg_a", "seg_b", "reuse", "reload"]
    table = ["| 指标 | 单位 | " + " | ".join(order) + " |", "|---|---|" + "---:|" * len(order)]
    cells = {}
    for r in rows:
        key = (r["metric"], r["unit"])
        cells.setdefault(key, {})[r["case_id"]] = " / ".join(
            (r["hand"], r["enumerated"], r["delta"])
        )
    for (metric, units), values in cells.items():
        table.append(f"| `{metric}` | {units} | " + " | ".join(values[c] for c in order) + " |")
    tests = run.record["tests"]
    doc = Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        run_id=run.id,
        command=run.record["command"],
        tests=tests["summary"],
        test_cmd=tests["command"],
        python=run.record["python"],
        deps="、".join(f"{k} {v}" for k, v in run.record["dependencies"].items()),
        table="\n".join(table),
        count=len(rows),
        matched=sum(Decimal(r["delta"]) == 0 for r in rows),
        status="通过" if passed else "失败，以下手算结论不能用于回归，请检查差异与测试记录",
    )
    (run.reports / "01_基准算例.md").write_text(doc, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=BASELINE)
    parser.add_argument("--run-id", default=datetime.now().strftime("gemm_%Y%m%d_%H%M%S"))
    args = parser.parse_args()
    config = args.config.resolve()
    _, cases = load_config(config)
    run = Run(args.run_id, "01")
    raw, comparisons = compare(run.id, cases, read_csv(HAND))
    # No implicit overrides. The YAML is the complete effective configuration.
    shutil.copyfile(config, run.results / "01_config.yaml")
    shutil.copyfile(HAND, run.results / "01_hand.csv")
    write_csv(run.results / "01_segments.csv", raw)
    csv_path = run.results / "01_reference.csv"
    write_csv(csv_path, comparisons)
    rows = read_csv(csv_path)
    run.test("tests/test_step01.py")
    mismatches = [(r["case_id"], r["metric"]) for r in rows if Decimal(r["delta"]) != 0]
    passed = not mismatches and run.record["tests"]["exit_code"] == 0
    plot(rows, run.figures / "01_reference.png")
    report(run, rows, passed)
    inputs = [config, HAND, TEMPLATE, ROOT / "pyproject.toml", *MATERIAL]
    for directory in ("experiments", "models", "tests"):
        inputs.extend(sorted((ROOT / directory).glob("*.py")))
    run.finish(
        inputs,
        passed=passed,
        cases=len(cases),
        segments=len(raw),
        comparisons=len(rows),
        mismatches=mismatches,
    )
    print(run.manifest)
    print(run.record["checks"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
