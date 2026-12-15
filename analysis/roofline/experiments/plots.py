"""Common labelled SVG plots for GEMM experiments."""
from matplotlib.figure import Figure
from matplotlib import rc_context


def annotate(ax, bars):
    ax.bar_label(bars, fmt="%.1f", padding=3, fontsize=8)


def save_svg(fig, path):
    with rc_context({"svg.fonttype": "none", "svg.hashsalt": "roofline"}):
        fig.savefig(path, metadata={"Date": None})


def plot(rows, path):
    idx = {r["case_id"]: r for r in rows}
    fig = Figure(figsize=(12.8, 5))
    a, b = fig.subplots(1, 2, gridspec_kw={"width_ratios": [1, 1.18]})
    fig.subplots_adjust(left=0.07, right=0.98, top=0.76, bottom=0.22, wspace=0.26)
    fig.text(
        0.04,
        0.9,
        "GEMM    /    Boundary workloads and DMA sensitivity",
        fontsize=17,
        weight="bold",
        color="#16384b",
    )
    fig.text(
        0.04,
        0.83,
        "TE = 32    ·    64³ blocks    ·    4 × 128-bit 1RW    ·    128 KiB    ·    global word interleaving",
        color="#365469",
    )
    for ax, title in [
        (a, "FP16   /   8 × 8, P_K = 2"),
        (b, "INT8   /   equal peak, 1024³, DMA 8 B/cycle"),
    ]:
        ax.set_title(title, loc="left", weight="bold", color="#16384b")
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=6)
        ax.grid(axis="y", color="#dae6eb")
        ax.set_axisbelow(True)
    for name, color in zip(
        ["square", "rectangle", "edge", "decode"], ["#225480", "#008479", "#c2562a", "#74569b"]
    ):
        a.plot(
            range(4),
            [
                100 * idx[name + "_FP16_8_2" + k]["utilization"]
                for k in ("", "_dma_12", "_dma_16", "_dma_32")
            ],
            lw=2,
            label=name,
            color=color,
            marker="o",
        )
    a.set_xticks(range(4), [8, 12, 16, 32])
    a.set_ylim(0, 103)
    a.set_ylabel("Utilization (%)")
    a.set_xlabel("DMA budget (B/cycle)")
    a.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=4, fontsize=8, frameon=False)
    names = ["4_4", "8_1", "8_4", "16_1", "16_4", "32_1"]
    values = [idx["square_INT8_" + x]["mac_per_cycle"] for x in names]
    annotate(b, b.bar(range(6), values, color=["#225480", "#008479"] * 3))
    b.set_ylim(0, max(values) * 1.2)
    b.set_ylabel("MAC/cycle")
    b.set_xticks(range(6), [x.replace("_", " / ") for x in names])
    b.set_xlabel("D / P_K    ·    peaks in pairs: 64, 256, 1024")
    save_svg(fig, path)


def render(run, cfg, rows, passed):
    plot(rows, run.figures / "09_sensitivity.svg")
    idx = {r["case_id"]: r for r in rows}
    base = "../../results/" + run.id
    tables = []
    for name in cfg["layers"]:
        r = idx[name + "_FP16_8_2"]
        tables.append(
            f"| {name} | {r['M']}×{r['N']}×{r['K']} | {r['u_mn']:.2%} | {r['u_k']:.2%} | {r['roof']:.3f} | {r['mac_per_cycle']:.3f} | {r['utilization']:.2%} | {r['short_beats']} |"
        )
    pairs = []
    for name in cfg["sensitivity_layers"]:
        for d, p, e, q in cfg["pairs"]:
            a, b = (idx[f"{name}_INT8_{i}_{j}"] for i, j in ((d, p), (e, q)))
            pairs.append(
                f"| {name} | {a['peak']} | {d}/{p} | {a['mac_per_cycle']:.4f} | {e}/{q} | {b['mac_per_cycle']:.4f} |"
            )
    changes = []
    for axis in cfg["sensitivity"]:
        group = [x for x in rows if x["axis"] == axis and x["scenario"] == "square"]
        changes.append(
            "| "
            + axis
            + " | "
            + "、".join(f"{x[axis]} → {x['cycles']:,} ({x['speedup']:.4f}×)" for x in group)
            + " |"
        )
    doc = f"""# 第 09 步 · 边界与敏感性

**校验{'通过' if passed else '未通过'}** · {run.id} · 解析模型和 Python 周期模拟。未测 RTL。

方阵 FP16、8×8、P_K=2 在 DMA 从 8 提至 12 B/周期时，吞吐由 117.00 升至 122.17 MAC/周期。继续提至 32 B/周期只升到 122.25。该点接近计算形状上界，进一步加宽 DMA 收益有限。M=1 时相同配置仅为 3.54 MAC/周期，需单独看输入复用和形状损失。

## 范围

按[分析计划](../../../../plan/GEMM_Roofline分析计划.md) §3、§7.3 第 09 步，读取同轮 02–08 配置和运行清单，复用形状、DMA、VRF、Bank 布局与队列模型。主扫描为 7 种负载 × 32 组精度与阵列组合。FP16、BF16 各 8 组，INT8 12 组，FP32 4 组。额外对四种负载在 FP16、D=8、P_K=2 下各作 15 项单因素对照。共 {len(rows)} 项，均完成解析和模拟。计划网格内未覆盖 0 项。未进行全部参数的笛卡尔积或第 10 步选型。

固定方案 A，64³ 分块、TE=32、222、128 KiB、4 Bank × 128 bit 1RW。按输入字节数重算槽大小与逐 Bank 上界，额外空间不足会中止。每条输入按 KMAX=4/输入字节数分片，C 始终为 4 B。采用第 08 步分段屏障、双输入暂存和上一块输出分段搬出。基准为全局交织、DMA 8 B/周期、Ara 16 B/周期、并发队列每流 8 字、读延迟一拍。BF16 与 FP16 只比较形状及流量，未验证数值运算或实际硬件支持。

![边界负载和同峰值阵列对照](../../figures/{run.id}/09_sensitivity.svg)

## FP16 代表点

吞吐及上界单位均为 MAC/周期。short_beats 为 DMA 与 Ara 有效长度不足 16 B 的请求总数。手算与 SPM 场景在此统一按整层计量，不能直接与前序单输出块周期比较。

| 负载 | M×N×K | M/N 利用率 | K 利用率 | 上界 | 模拟 | 总利用率 | short_beats |
|---|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(tables)}

decode 的单行输出只能启用阵列的一行。edge 的最后 K 段只剩一个元素，FP16 的 P_K=2 产生闲置，行列边缘还会产生非整拍访问。具体闲置槽数见原始表。

## INT8 同峰值

每行采用相同负载、精度、分块、TE、端口和队列。两种组织仅变更 D 和 P_K。单位为 MAC/周期。

| 负载 | 峰值 | D/P_K | 模拟 | D/P_K | 模拟 |
|---|---:|---|---:|---|---:|
{chr(10).join(pairs)}

方阵的三组配对分别达到 62.51、215.52 和 215.56 MAC/周期，每对两种组织的周期相同。完整 tile 下同峰值使单条指令工作周期相同，本模型又未给不同归约树增加额外延迟。不能据此推断实际面积和时序等价。

## 敏感性

方阵基准 {idx['square_FP16_8_2']['cycles']:,} 周期。括号为基准周期除以变化后的周期。depth 为每流最大在途字数，mode 控制 DMA 搬入搬出是否交错。latency 为读返回周期数。policy 改变分组，variant 分别移动 B 一个字、每行增加一个字。所有变体单独与基准比较。

| 因素 | 取值 → 整层周期（相对速度） |
|---|---|
{chr(10).join(changes)}

## 上界与限制

整层 F=MNK，模拟吞吐为 F/总周期。按第 02 步指令形状、第 03 步独立块搬移和第 04 步局部保留计算需求。每项上界使用 F×可用速率/对应字节数。DMA 按搬入搬出之和，Ara 按串行装载和存储，SPM 合计 64 B/周期，VRF 按 lane 字读取和输入写回共 256 B/周期，入口按实际形状及广播输入计算。另用各屏障阶段最忙 Bank 字次数之和求服务上界。逐项检查越界 {sum(x['violation'] for x in rows)} 条。未达 80% 目标 {sum(not x['pass80'] for x in rows)} 条，保留在原始表中。VRF 和阵列入口仅提供上界，未模拟实际 VRF 仲裁。

12、32 B/周期采用相邻周期累计配额向下取整之差，分别为每四拍三笔、每拍最多两笔。尾拍仍占一笔。通过与 08 阶段引擎在 8、16 B/周期的对照及原尾块回放校验。实际发射能力、读延迟、部分写、布局和重叠仍需 RTL 校准。

[配置]({base}/09_config.yaml) · [原始数据]({base}/09_sensitivity.csv) · [覆盖]({base}/09_coverage.csv) · [测试]({base}/09_tests.txt) · [清单]({base}/09_manifest.json)

工作目录 analysis/roofline。{run.record['tests']['summary']}。未保留逐拍中间文件。后续汇总可使用本步的同峰值对照、目标达成标志、各资源上界和前序结果。

```bash
{run.record['command']}
ROOFLINE_RUN_ID={run.id} python3 -m pytest -q tests/test_step09.py
```
"""
    (run.reports / "09_边界与敏感性.md").write_text(doc, encoding="utf-8")


def tradeoffs(path, tiers, fixed, best):
    """Show only matched full-layer comparisons, without mixing load shapes."""
    fig = Figure(figsize=(12, 8), layout="constrained")
    fig.suptitle(
        "FP16    /    1024³    ·    DDR 256 bit    ·    RR    ·    25% CPU pressure",
        weight="bold",
        fontsize=16,
    )
    axes = fig.subplots(2, 2)
    for ax, (key, title) in zip(
        axes.flat,
        [
            ("mac_per_cycle", "Throughput (MAC/cycle)"),
            ("utilization", "Array utilization (%)"),
            ("cpu_p99", "CVA6 P99 (cycles)"),
            ("spm_reserved_B", "Logical SPM footprint (KiB)"),
        ],
    ):
        scale = {"utilization": 100, "spm_reserved_B": 1 / 1024}.get(key, 1)
        for series, off, color, label in [
            (fixed, -0.19, "#45677e", "Fixed 64 × 64 × 128"),
            (best, 0.19, "#078577", "Best tested block"),
        ]:
            ax.bar(
                [i + off for i in range(len(tiers))],
                [series[t][key] * scale for t in tiers],
                width=0.37,
                color=color,
                label=label,
            )
        if key == "utilization":
            ax.axhline(80, ls="--", color="#b24c31", lw=1.3)
        ax.set_xticks(range(len(tiers)), tiers)
        ax.set_title(title)
        ax.set_axisbelow(True)
        ax.grid(axis="y", alpha=0.16)
    axes[0, 0].legend(fontsize=8)
    fig.supxlabel(
        "B  8×8 / 2     ·     M1–M4  16×16 / 1     ·     H1–H2  16×16 / 2     ·     15_summary.csv",
        fontsize=10,
    )
    save_svg(fig, path)
