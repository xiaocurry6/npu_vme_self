"""Step 04 tables and charts, read back from the exported data."""
from collections import defaultdict
from string import Template

from experiments.common import ROOT, read_csv

TEMPLATE = ROOT / "experiments/step04_report.md"


def plot(points, intervals, path):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(13, 8.3), facecolor="white")
    (ara, spm), (vrf, detail) = fig.subplots(2, 2)
    fig.subplots_adjust(left=0.062, right=0.98, top=0.86, bottom=0.085, hspace=0.59, wspace=0.20)
    fig.suptitle(
        "FP16 GEMM    /    1024³    /    64³ blocks    /    80% target",
        y=0.97,
        weight="bold",
        fontsize=16,
        color="#142f46",
    )
    blue, orange, green, purple = "#136589", "#c1521d", "#218473", "#635596"
    labels = [f"{d}/{p}" for d, p in points]
    for ax, title in zip(
        (ara, spm, vrf, detail),
        (
            "Ara input loads",
            "SPM read + write",
            "VRF input reads and full array intake",
            "Block handover   ·   D=8, P_K=2",
        ),
    ):
        ax.set_title(title, fontsize=12, color="#142f46", weight="bold", pad=12)
        ax.spines[:].set_visible(False)
        ax.tick_params(which="both", length=0, pad=6, colors="#284555", labelsize=9)
        ax.set_axisbelow(True)
        ax.set_ylabel("B/cycle")
        ax.grid(axis="y", color="#dae5ed")
        if ax != detail:
            ax.set_yscale("log", base=2)
            ax.set_xticks(range(len(labels)), labels)
            ax.set_xlabel("D / P_K", labelpad=6)
            ticks = [1, 4, 16, 64, 256, 1024]
            ax.set_yticks(ticks, [str(t) for t in ticks])
            ax.set_ylim(0.5, 1024 if ax != ara else 512)

    def curve(ax, field, label, color, spm_mode="reuse", vrf_mode="local", style="-", marker="o"):
        values = [float(grp["80", spm_mode, vrf_mode][field]) for grp in points.values()]
        ax.plot(
            range(len(labels)),
            values,
            marker=marker,
            lw=1.9,
            ms=5,
            color=color,
            ls=style,
            label=label,
        )

    curve(ara, "ara_load_B_per_cycle", "Reuse", blue)
    curve(ara, "ara_load_B_per_cycle", "Reload", orange, "reload")
    ara.axhline(16, ls="--", lw=1.4, color="#943148", label="16 B/cycle reference")
    for mode, color in (("reuse", blue), ("reload", orange)):
        curve(spm, "spm_total_B_per_cycle", mode.title() + " mean", color, mode)
        curve(
            spm,
            "max_total_B_per_cycle",
            mode.title() + " max window",
            color,
            mode,
            style="--",
            marker="x",
        )
    curve(vrf, "vrf_read_B_per_cycle", "Local", blue)
    curve(vrf, "vrf_read_B_per_cycle", "Broadcast", orange, vrf_mode="broadcast")
    curve(
        vrf,
        "vrf_word_read_B_per_cycle",
        "Broadcast, lane words",
        green,
        vrf_mode="broadcast",
        style="--",
        marker="x",
    )
    curve(vrf, "array_peak_B_per_cycle", "Array peak", purple, style=":", marker="s")
    stages = [
        x
        for x in intervals
        if x["window_set"] == "main_reuse" and 120 <= int(x["start_tick"]) < 160
    ]
    for field, label, color in (
        ("read", "SPM read", blue),
        ("write", "SPM write", orange),
        ("total", "Combined", green),
    ):
        xs = [int(x["start_tick"]) / 8 for x in stages] + [int(stages[-1]["end_tick"]) / 8]
        ys = [float(x[f"ref_{field}_B_per_cycle"]) for x in stages]
        detail.step(xs, ys + ys[-1:], where="post", lw=2.3, color=color, label=label)
    detail.set_xlim(15, 20)
    detail.set_ylim(0, 36)
    detail.set_xticks([15, 16, 17, 17.5, 18, 19, 20], ["15", "16", "17", "17.5", "18", "19", "20"])
    detail.set_xlabel("Logical segment index   /   SPM reuse", labelpad=6)
    detail.axvspan(17, 17.5, color=orange, alpha=0.1)
    detail.text(17.25, 26.7, "25.6", ha="center", color=green, weight="bold")
    for ax in (ara, spm, vrf, detail):
        ax.legend(
            frameon=False,
            loc="upper left",
            fontsize=8.8,
            ncol=2,
            columnspacing=1,
            handlelength=1.6,
            handletextpad=0.55,
        )
    fig.savefig(path, dpi=150)


def tables(points):
    memory, feed = [], []
    for (d, pk), group in points.items():

        def value(field, mode="reuse", vrf="local"):
            return f"{float(group['80',mode,vrf][field]):g}"

        def pair(field, pct="80"):
            return " / ".join(
                f"{float(group[pct,m,'local'][field]):g}" for m in ("reuse", "reload")
            )

        memory.append(
            f"| {d}×{d} | {pk} | {pair('ara_load_B_per_cycle')} | {value('ara_store_B_per_cycle')} | "
            f"{pair('spm_total_B_per_cycle')} | {pair('max_total_B_per_cycle')} | "
            f"{pair('spm_total_B_per_cycle','100')} |"
        )
        feed.append(
            f"| {d}×{d} | {pk} | {value('vrf_read_B_per_cycle')} | "
            f"{value('vrf_read_B_per_cycle',vrf='broadcast')} | "
            f"{value('vrf_word_read_B_per_cycle',vrf='broadcast')} | "
            f"{value('array_input_B_per_cycle')} | {value('array_peak_B_per_cycle')} |"
        )
    return "\n".join(memory), "\n".join(feed)


def render(run, cfg, passed):
    rows = read_csv(run.results / "04_traffic.csv")
    points = defaultdict(dict)
    for r in rows:
        if r["trace_id"] == "main":
            points[r["D"], r["P_K"]][r["utilization_pct"], r["spm_mode"], r["vrf_mode"]] = r
    plot(points, read_csv(run.results / "04_intervals.csv"), run.figures / "04_traffic.png")
    memory, feed = tables(points)
    test = run.record["tests"]
    doc = Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        run=run.id,
        folder=f"../../results/{run.id}",
        status="通过" if passed else "未通过，请先核查测试记录",
        array_table=feed,
        memory_table=memory,
        revision=cfg["rtl"]["revision"],
        root=cfg["ara_root"],
        tests=test["summary"],
        command=run.record["command"],
        test_cmd=test["command"],
    )
    (run.reports / "04_SPM读写与内部供数.md").write_text(doc, encoding="utf-8")
