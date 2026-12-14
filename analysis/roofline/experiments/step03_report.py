"""Render the step 03 report and figure from the saved layer, block and lifetime data."""

from experiments.common import Run, read_csv


def plot(main, buffers, path):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(13, 4.9), facecolor="white")
    left, right = fig.subplots(1, 2)
    fig.subplots_adjust(left=0.063, right=0.985, top=0.77, bottom=0.19, wspace=0.28)
    fig.suptitle(
        "FP16 → FP32   /   1024³ GEMM   /   64³ blocks   /   TE = 32",
        fontsize=15,
        color="#142f46",
        weight="bold",
        y=0.96,
    )
    for ax, title in [
        (left, "Minimum average DMA bandwidth"),
        (right, "Live SPM slots across output blocks"),
    ]:
        ax.set_title(title, weight="bold", pad=12, fontsize=12, color="#142f46")
        ax.spines[:].set_visible(False)
        ax.tick_params(axis="both", which="both", length=0, pad=6, labelsize=9, colors="#284555")
        ax.set_axisbelow(True)
    ticks = range(len(main))
    for pct, color, dy in (("100", "#c25218", 10), ("80", "#146887", -15)):
        values = [float(pair[pct]["dma_B_per_cycle"]) for pair in main.values()]
        left.plot(ticks, values, color=color, marker="o", lw=2, label=f"{pct}% target")
        for i, value in enumerate(values):
            left.annotate(
                f"{value:g}",
                (i, value),
                xytext=(0, dy),
                textcoords="offset points",
                fontsize=9,
                ha="center",
                color=color,
                weight="bold",
            )
    left.set_yscale("log", base=2)
    left.set_ylim(0.38, 320)
    left.set_yticks(
        [0.5, 1, 2, 4, 8, 16, 32, 64, 128, 256],
        ["0.5", "1", "2", "4", "8", "16", "32", "64", "128", "256"],
    )
    left.set_xticks(ticks, [f"{d} / {pk}" for d, pk in main])
    left.set_xlabel("D / P_K", labelpad=10)
    left.set_ylabel("B/cycle")
    left.grid(axis="y", color="#dae5ed")
    left.legend(frameon=False, loc="upper left", fontsize=9)
    slots = ["A0", "A1", "B0", "B1", "C0", "C1"]
    colors = {"A": "#146887", "B": "#23846c", "C": "#c25218"}
    for b in buffers:
        begin, end = int(b["alloc_epoch"]), int(b["release_epoch"])
        if b["trace_id"] != "main" or end <= 13 or begin >= 36:
            continue
        y = slots.index(b["slot"])
        right.broken_barh(
            [(begin, end - begin)],
            (y - 0.365, 0.73),
            facecolors=colors[b["tensor"]],
            edgecolors="white",
            lw=0.8,
        )
    right.set_xlim(13, 36)
    right.set_ylim(5.7, -0.65)
    right.set_yticks(range(6), [s + ("  16 KiB" if s[0] == "C" else "    8 KiB") for s in slots])
    right.set_xticks(range(14, 36, 2))
    right.set_xlabel("Logical K-segment index", labelpad=10)
    right.grid(axis="x", color="#dae5ed")
    peak = int(next(iter(main.values()))["80"]["peak_epoch"])
    right.axvspan(peak, peak + 1, facecolor="#ffa928", alpha=0.25)
    right.axvline(peak + 0.5, color="#4c3215", linestyle="--", lw=1)
    right.text(
        22, 5, "All six slots live at 32", va="center", ha="center", fontsize=10, color="#142f46"
    )
    fig.savefig(path, dpi=160)


def render(run: Run, passed: bool):
    folder = f"../../results/{run.id}"
    rows = read_csv(run.results / "03_dma.csv")
    buffers = read_csv(run.results / "03_buffers.csv")
    blocks = read_csv(run.results / "03_blocks.csv")
    reg = read_csv(run.results / "03_regression.csv")
    main = {}
    small = []
    for r in rows:
        if r["trace_id"] == "main":
            main.setdefault((r["D"], r["P_K"]), {})[r["utilization_pct"]] = r
        else:
            values = " | ".join(
                str(int(r[k]) // 1024)
                for k in (
                    "dma_a_B",
                    "dma_b_B",
                    "dma_out_B",
                    "dma_B",
                    "spm_reserved_B",
                    "spm_peak_B",
                )
            )
            small.append(f"| `{r['case_id']}` | {r['strategy']} | {r['order']} | {values} |")
    plot(main, buffers, run.figures / "03_dma.png")
    table = []
    for (d, pk), pair in main.items():
        a, b = pair["80"], pair["100"]
        table.append(
            f"| {d}×{d} | {pk} | {a['peak_mac_per_cycle']} | "
            f"{int(a['budget_cycles']):,} | {float(a['dma_B_per_cycle']):g} | "
            f"{int(b['budget_cycles']):,} | {float(b['dma_B_per_cycle']):g} |"
        )
    record = run.record
    test = record["tests"]
    example = next(b for b in blocks if b["case_id"] == "dma_fp16_d8_p2_u80")
    doc = f"""# 第 03 步 · DMA 与工作集

**验收{'通过' if passed else '失败，请核对回归差异与测试记录'}** · `{run.id}` · Python 逻辑事件枚举与解析估算

FP16 → FP32、1024³、64³ 分块、方案 A 全双缓冲下，8 组阵列的整层 DMA 有效载荷均为 **68 MiB**，SPM 紧凑预留与逻辑占用峰值均为 **64 KiB**。80% 目标下，DMA 最低平均需求随峰值从 **0.85 增至 108.8 B/周期**。固定分块时，变化来自完成同一工作量的周期预算。

![8 组阵列的带宽下限与 A/B/C 六份缓冲的逻辑存活区间](../../figures/{run.id}/03_dma.png)

左图横轴为阵列边长 D 与 K 并行度 P_K，纵轴为以 2 为底的对数刻度。右图仅示意主场景第 13–35 段，横轴是 K 段序号。虚线处 6 份缓冲同时存活。图中未给出实际发起周期或服务时间。

## 输入和统计范围

- 依据 [分析计划](../../../../plan/GEMM_Roofline分析计划.md) §4.1–4.3、§5.2、§7.2 和 §7.3 第 03 步。缓冲交接参考 [DMA 设计要点](../../../../plan/NPU_DMA设计要点.md) §5。
- 读取 [01 配置]({folder}/01_config.yaml)、[01 手算及枚举结果]({folder}/01_reference.csv)、[02 配置]({folder}/02_config.yaml)、[02 预算]({folder}/02_array.csv) 和 [02 形状]({folder}/02_shapes.csv)，核验两步的运行记录与文件摘要。[03 生效配置]({folder}/03_config.yaml) 保存尺寸、遍历与保留方式、双缓冲及存活区间假设。
- A 已排为 K×M，B 为 K×N，输入每元素 2 B，初始 C 为零，最终 C 每元素 4 B。主场景先遍历 M 块再在行内遍历 N 块，块间不保留输入。每个输出块占 4 个 32×32 矩阵 tile，沿全部 K 累加。矩阵 tile、VRF、DMA FIFO 不计入 SPM。
- 第 02 步使用 32³ 分块。此处按 64³ 重新拆分，TE=32、KMAX=2，整层仍有 524,288 条 (32,32,2) 指令。逐组核对 MAC、峰值、指令形状和次数、理想周期及预算，8 组 × 2 档全部相符。

## 主场景的搬移量和最低带宽

每段 A、B 各搬入 `2×64×64 = 8,192 B`。单个输出块覆盖 16 段 K，搬入 256 KiB，最后仅搬出一次 16 KiB 的 C，合计 272 KiB。256 个输出块共有 4,096 段，记录 8,192 次输入和 256 次最终输出。

| 范围 | MAC | A 搬入 | B 搬入 | C 搬出 | DMA 合计 |
|---|---:|---:|---:|---:|---:|
| 完整输出块 | 4,194,304 | 128 KiB | 128 KiB | 16 KiB | 272 KiB |
| 整层 | 1,073,741,824 | 32 MiB | 32 MiB | 4 MiB | 68 MiB |

§4.2 闭式校验为 `2×K×[M×ceil(N/N_b)+N×ceil(M/M_b)]+4×M×N = 71,303,168 B`，与实际枚举差 0 B。计算强度为 `256/17 ≈ 15.0588 MAC/B`。目标周期预算 `T=MAC/(u×D²×P_K)`，DMA 需求 `(搬入+搬出)/T`。1 KiB=1024 B，1 MiB=1024 KiB。

| 阵列 | P_K | 峰值 MAC/周期 | 80% 整层周期 | 80% B/周期 | 100% 整层周期 | 100% B/周期 |
|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(table)}

主场景各输出块相同，完整输出块与整层的平均需求一致。例如 8×8、P_K=2、80% 时，单块预算 {int(float(example['budget_cycles'])):,} 周期，搬入和搬出分别需要 {example['dma_in_B_per_cycle']}、{example['dma_out_B_per_cycle']} B/周期，合计 {example['dma_B_per_cycle']} B/周期。该值仅为总有效载荷的平均下限。

## 缓冲副本与存活峰值

每份紧凑大小取最大有效分块。主场景 A、B、C 每份分别占 8、8、16 KiB，两套共 `2×(8+8+16)=64 KiB`。保留完整输入面板时相应副本按完整 K 分配。SPM 预留包含全部副本，逻辑峰值只累计区间重叠的在用副本。

1. 从 1 开始为每次 K 段计算编号，0 表示首次预取。每个张量的两份缓冲轮换使用。输入在首次使用前一段预留，到最后一次使用所在段结束时释放。完整面板内多段共用同一次分配。
2. C 从首次写入时预留。方案 A 在最后一段写 C，B 从首段写部分和，C 从首组完成时写入子块。部分和与最终 C 使用同一缓冲。按保守交接假设，上一块的 C 保留至下一块最后一段结束，最后一块多留一段搬出。
3. 以左闭右开区间累计在用字节，同一边界先释放再分配。主场景 C0 首次存活于 `[16,33)`，C1 首次存活于 `[32,49)`。第 32 段恰好还有当前和下一段的两套 A/B，共 64 KiB。该假设未验证搬出能否在释放前完成。

## 小例验证

以下各项以 KiB 计，固定 8×8、P_K=2、目标 80%。MN 表示外层遍历 M、内层遍历 N，NM 相反。输入命中时链接先前的搬入编号，按首次实际搬入计费。闭式公式仅作为独立输出块基线。

| 编号 | 方案 | 顺序 | A 搬入 | B 搬入 | C 搬出 | DMA 合计 | SPM 预留 | 同时在用峰值 |
|---|---|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(small)}

- **跨块复用**　64³、32³ 分块，共 2×2 个输出块，每块两段 K。沿 N 保留相同行块的完整 A 面板，或沿 M 保留相同列块的完整 B 面板。两种保留方式均把 DMA 从 48 降至 40 KiB，所保留张量的每份缓冲由 2 增至 4 KiB，双缓冲总预留增加 4 KiB。
- **方案 C 重读**　128×128×64、128×128×32 分块。B 在每段 K 内遍历所有子块，C 按四组 64×64 顺序逐组完成全部 K，每组最多 4 个矩阵 tile。每组重新搬入所需输入时，A 与 B 都读两遍，DMA 比 B 增加 32 KiB。将 A、B 面板按完整 K 保留在 SPM 后，组间无需再次从 DDR 搬入，DMA 从 128 降至 96 KiB。相对逐组重读，双缓冲预留增加 48 KiB，在用峰值增加 16 KiB。
- 三个 128×128 输出块对照都只有一个输出块，最终只搬出 64 KiB 一次。B 的中间 C 不跨 DDR，C 的已完成子块先汇成一个输出块。第二份 C 在这些单块小例中未启用。

## 校验与复现

[测试输出]({folder}/03_tests.txt) 为 `{test['summary']}`。覆盖尾块逐元素枚举、输入复用、末段搬出、槽位复用、占用峰值、跨步骤预算和 CSV 一致性。[01 回归]({folder}/03_regression.csv) 的 {sum(float(r['delta'])==0 for r in reg)}/{len(reg)} 项一致，比较原输出块的输入、输出、合计、全双缓冲预留和 DMA 平均需求。

- [整层汇总]({folder}/03_dma.csv) 和 [输出块]({folder}/03_blocks.csv) 按 case_id 关联。主场景 16 条记录共用一份逻辑搬移与存活数据。
- 按 trace_id 关联 [搬移事件]({folder}/03_events.csv)、[K 段与复用关系]({folder}/03_segments.csv) 和 [缓冲存活区间]({folder}/03_buffers.csv)。字段说明见 [README](../../README.md#第-03-步数据字典)，版本与文件摘要见 [运行记录]({folder}/03_manifest.json)。

在 `analysis/roofline/` 执行的入口和入口内的测试命令如下。重新生成完整产物需使用同轮前两步已完成且尚未写入第 03 步的新编号。

```bash
{record['command']}
{test['command']}
```

## 局限与交接

本步指定实验已全部运行。没有验证 DDR 或 DMA 持续吞吐、启动开销、搬移与计算重叠、数据可见性、SRAM 对齐与填充、Bank 分布及端口时序。忽略描述符、打包、转置及协议开销。逻辑存活峰值受预取和释放策略影响，物理容量仍需后续布局复核。

第 04 步需同轮的 02 指令形状、预算及 03 配置、分段、搬移与缓冲记录，并按计划读取 Ara RTL。第 04–10 步尚未执行。
"""
    (run.reports / "03_DMA与工作集.md").write_text(doc, encoding="utf-8")
