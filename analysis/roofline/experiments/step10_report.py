"""Render the decision tables and source-labelled charts."""
from matplotlib.figure import Figure
from experiments.plots import save_svg


def figures(run, base, bounds):
    fig = Figure(figsize=(10, 6.6), layout="constrained")
    fig.suptitle(
        "FP16   /   1024³   ·   8 × 8, PK 2   ·   64³, TE 32   ·   09 square_FP16_8_2",
        weight="bold",
    )
    for ax, (name, bw, key) in zip(
        fig.subplots(2, 2).flat,
        [
            ("DMA", 8, "dma_roof"),
            ("Ara serial", 16, "ara_roof"),
            ("SPM R+W", 64, "spm_roof"),
            ("VRF R+W", 256, "vrf_roof"),
        ],
    ):
        shape = float(base["shape_roof"])
        intensity = float(base[key]) / bw
        x = [0, shape / bw, max(1.6 * shape / bw, 1.2 * intensity)]
        ax.plot(x, [0, shape, shape], color="#086977", lw=2.5)
        ax.axhline(0.8 * shape, ls="--", color="#8999a4")
        ax.scatter(intensity, float(base["mac_per_cycle"]), color="#c35125", zorder=4)
        ax.set(
            title=f"{name}    /    {bw} B/cycle",
            xlabel="Intensity (MAC/B)",
            ylabel="MAC/cycle",
            ylim=(0, 148),
            xlim=(0, x[-1]),
        )
        ax.text(
            0.04,
            0.1,
            f"I = {intensity:.2f}    ·    simulation {float(base['mac_per_cycle']):.2f}\nDashed line = 80% target",
            transform=ax.transAxes,
            fontsize=9,
        )
    save_svg(fig, run.figures / "10_roofline.svg")
    fig = Figure(figsize=(11, 5), layout="constrained")
    fig.suptitle(
        "FP16   /   1024³   ·   80%   ·   copies 222   ·   05_bounds, analytical only",
        weight="bold",
    )
    axes = fig.subplots(1, 2)
    for ax, kind, xs, xlabel, ylabel, field in zip(
        axes,
        ["min_capacity", "min_dma"],
        [[8, 12, 16, 32], [64, 128, 256, 512]],
        ["Effective DMA (B/cycle)", "SPM capacity (KiB)"],
        ["Minimum working set (KiB)", "Minimum DMA (B/cycle)"],
        ["spm_KiB", "dma_B_per_cycle"],
    ):
        for i, (d, k) in enumerate([(4, 1), (4, 2), (8, 1), (8, 2), (16, 1), (16, 2)]):
            y = [float(bounds[80, d, k, kind, x][field] or "nan") for x in xs]
            ax.plot(xs, y, marker="os^DvX"[i], lw=2, ms=10 - i, label=f"D{d} / PK{k}")
        ax.set(yscale="log", xscale="log", xlabel=xlabel, ylabel=ylabel)
        ax.set_xticks(xs, labels=xs)
        ticks = (
            [16, 32, 64, 128, 256, 512, 1024, 2560]
            if kind == "min_capacity"
            else [0.35, 0.5, 1, 2, 4, 8, 16]
        )
        ax.set_yticks(ticks, labels=ticks)
        ax.minorticks_off()
        ax.grid(alpha=0.2)
    axes[0].axhline(512, color="#777777", ls="--")
    axes[1].axhline(8, color="#777777", ls="--")
    axes[1].legend(fontsize=8, ncol=2, loc="lower left", bbox_to_anchor=(0, 1))
    fig.supxlabel(
        "D32 has no solution. Missing points fail the scan. Dashed references: 512 KiB and 8 B/cycle.",
        fontsize=10,
    )
    save_svg(fig, run.figures / "10_capacity_bandwidth.svg")


def publish(run, a, b, bounds, data):
    figures(run, data["square_FP16_8_2"], bounds)
    s = {x["case_id"]: x for x in b}
    rid = run.id
    res = f"../../results/{rid}"
    fig = f"../../figures/{rid}"
    lines = [
        f"""# 第 10 步 · 单 Tile GEMM 结论与选型

**P1 建议**　FP16→FP32、1024³、8×8、P_K=2、80% 整层目标。优先验证 128 KiB、2×128 bit 1RW，按物理字轮转，B 起址偏移 16 B，无行填充。64×64×128、TE32、A 策略、A/B/C 各双缓冲。DMA 平均下界 6.8 B/周期，模拟采用 8 B/周期。需求下界不能保证按时交接。

## 证据与复核

同轮 {rid} 的 01–09 配置、原始表、测试与报告按清单校验。01–04 提供 MAC 计量、形状、搬移与供数规则，05–07 筛选分块、端口和地址，08–09 为 Python 时序模拟。[输入与测试清单]({res}/10_manifest.json) 记录哈希。本步测试 {run.record['tests']['summary']}。核对组合唯一性、跨表参数、单位、预算、上界和 Bank 高水位。没有 RTL 实测。

- 从 [08 配置]({res}/08_config.yaml) 的 two 追溯 [05 扫描]({res}/05_scan.csv) s063056 → [06 组织]({res}/06_sram.csv) c128_1RW_n2_w128 → [07 布局]({res}/07_layout.csv) striped_offset → [08 时序]({res}/08_timing.csv) two_concurrent_banks。逻辑 96 KiB，另留 16 B 间隙，单 Bank 最高 49168 B。整层读写各 6.8，窗口合计最高 19.2，结构峰值 32 B/周期。1073741824 MAC / 9179168 周期 / 128 = 91.39%，比 10485760 周期预算早 1306592 周期。冲突率 12.61%，相对同调度无冲突基线增加 0 周期。4 个 K 段超过从启动累计的预算，最迟超 3104 周期。若要求每段按时，暂不签核。
- four 同容量同峰值，4×64 bit 条带加 B 偏移 16 B，周期相同。首选 two 便于用单字承接 16 B 请求。四 Bank 改为集中 pingpong 后多 264419 周期，优先改布局。单 Bank 256 bit 从 1RW 改 1R1W 可分离同拍读写，额外周期从 279 降至 31，同向竞争仍存在。64 KiB、2×256 bit、K_b=32 的 221 备选只用 9177089 周期，111 需 17311712 周期。容量优先可验证 221。无宏面积或功耗排名。
- 淘汰 s116740 → c128_1RW_n2_w128 → pingpong_base。FP16、4×4、P_K=1、128×128×32、TE64、221。总计 96 KiB，按 [Bank 明细]({res}/07_bank_usage.csv) 分为 80 和 16 KiB，Bank 0 超出 64 KiB 深度 16 KiB。仅解析评估，未模拟该布局。

![代表双缓冲时间线]({fig}/08_timeline.svg)

## 分层限制

F=MNK，P=D²P_K，T=F/(P×目标比例)。平均需求为整层字节数除以 T。各层上界为 min(P_shape, F×该层带宽/字节数)。图中横轴分别使用各层流量，橙点为模拟吞吐。09 另计串行 Ara、入口与分阶段 Bank 上界，05 上界按独立方向筛选，未计布局。08 行沿用 05 解析上界。固定基线 09 使用块内 A/B 复用、VRF 局部保留、C 从零开始，VRF 结构上限含输入写回。

![分层 Roofline]({fig}/10_roofline.svg)

[09 原始数据]({res}/09_sensitivity.csv) 与 [敏感性图]({fig}/09_sensitivity.svg) 中，FP16 8×8、P_K=2 固定 64³ 时，DMA 8、12、32 对应 {', '.join(format(float(data['square_FP16_8_2'+suffix]['mac_per_cycle']),'.2f') for suffix in ('','_dma_12','_dma_32'))} MAC/周期。M=1 时形状上界仅 16，模拟 {float(data['decode_FP16_8_2']['mac_per_cycle']):.2f}。同精度 32×32、P_K=2 的 80% 需求为 VRF 读写 307.2，超过 256。扩大 DMA 无法弥补形状、VRF 或单 Bank 过载。

## 全双缓冲的容量与带宽边界

[05 边界]({res}/05_bounds.csv) 与 [分块图]({fig}/05_tiling_heatmap.svg)。FP16、1024³、222，仅解析评估。每格独立选块，按目标、D、P_K、kind、fixed 查 case_id。左列固定 DMA 8/12/16/32，右列固定容量 64/128/256/512。— 表示扫描无解。05 允许分别检查 Ara 读写，协议、逐 Bank 与交接仍需复核。其他精度只有固定基线，跨分块最小值待验证。

![容量与带宽]({fig}/10_capacity_bandwidth.svg)

|目标|D / P_K|最小占用 KiB|最低 DMA B/周期|
|---|---|---|---|"""
    ]
    for u in (80, 100):
        for d in (4, 8, 16, 32):
            for k in (1, 2):

                def vals(kind, xs, key):
                    return " / ".join(bounds[u, d, k, kind, x][key] or "—" for x in xs)

                lines.append(
                    f"|{u}%|{d} / {k}|{vals('min_capacity',[8,12,16,32],'spm_KiB')}|{vals('min_dma',[64,128,256,512],'dma_B_per_cycle')}|"
                )
    lines.append(
        f"""
16×16、P_K=2 至少占 160 KiB，64/128 档差 96/32 KiB。80% 且 DMA 8 时需 2560 KiB，比最大档多 2048 KiB。100% 时 2560 KiB 的候选需 DMA 10，差 2，且同一 Ara 串行口合计需 18，超出 2。32×32 两档在 80% 时最少装载 25.6/51.2，超过 Ara 16 达 9.6/35.2，100% 时差 16/48 B/周期。

## 固定方案对照

[整层表]({res}/10_summary.csv) 与 [SRAM 表]({res}/10_sram.csv) 按 case_id 关联。以下 1024³、64³、TE32、A、222、DMA 8、128 KiB、4×128 bit 1RW、无填充全局条带。每组按 80% / 100% 顺序列需求与缺口，编号为源编号加 _u80 或 _u100。P_shape 等于峰值，M/N 与 K 利用率均为 1。峰值单位 MAC/周期，带宽 B/周期。09 缺无冲突配对和逐段期限，额外周期及交接待验证。持续值为完成字节数除以整层周期。冲突率为竞争字请求占比。

80% 通过的组合可沿用该组织作候选。固定参数下有必要资源缺口为理论不可达，模拟通过为模型下满足目标，余下模拟未达且改进空间信息不足待验证。100% 均未达，启动和排空也计时。缺口为该组唯一基线距目标的百分点。"""
    )
    for prec in ("FP16", "BF16", "INT8", "FP32"):
        group = [(r, q) for r, q in zip(a[:32], a[32:64]) if r["precision"].startswith(prec)]
        lines.append(
            f"""
### {prec} · 整层

|源编号|D / P_K|峰值|最低 DMA|占用 KiB|读=写|入口峰值|VRF 读|上界 / 限制|模拟|缺口 pp|
|---|---|---|---|---|---|---|---|---|---|---|"""
        )
        for r, q in group:
            rate = lambda key: f"{r[key]:g}/{q[key]:g}"
            lines.append(
                f"|{r['parent_case_id']}|{r['D']} / {r['P_K']}|{r['peak']}|{rate('dma_min')}|{r['spm_KiB']:g}|{rate('spm_read')}|{r['array_peak']}|{rate('vrf_read')}|{r['u_roof']:.2%} {r['limit'].replace('|','+')}|{r['utilization']:.2%}|{r['shortfall_pp']:.2f}/{q['shortfall_pp']:.2f}|"
            )
        lines.append(
            """
|源编号|Bank 最高 B|需求读=写|需求合计|持续读 / 写|冲突率|
|---|---|---|---|---|---|"""
        )
        for r, q in group:
            x, y = s[r["case_id"]], s[q["case_id"]]
            lines.append(
                f"|{r['parent_case_id']}|{x['bank_max_B']}|{x['read_req']:g}/{y['read_req']:g}|{x['total_req']:g}/{y['total_req']:g}|{x['read_sustained']:.3f} / {x['write_sustained']:.3f}|{x['conflict_rate']:.2%}|"
            )
    lines.append(
        """
## 未验证项与后续输入

两表另含 08 的十个方阵并发方案和 07 的一个静态淘汰点。未重新扫描或模拟。下一阶段需 SRAM 宏深度、字节写使能、读延迟和频率，DMA 有效带宽及换向轨迹，Ara / VRF 仲裁、局部保留能力、交接硬期限与 RTL 计数器。尚未执行 RTL 校准。"""
    )
    (run.reports / "10_结论与选型.md").write_text("\n".join(lines) + "\n")
