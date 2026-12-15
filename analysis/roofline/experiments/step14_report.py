"""Step 14 paired comparisons, with the requested pressure and latency curves."""
from matplotlib.figure import Figure
from experiments.plots import save_svg


def publish(run, rows, policy, checks):
    fig = Figure(figsize=(12, 7), layout="constrained")
    axes = fig.subplots(2, 3)
    fig.suptitle("FP16   /   DMA and DDR 256 bit    ·    14_arbitration.csv", weight="bold")
    for col, top in enumerate(("T1", "T2", "T3")):
        for rule, color in zip(("RR", "WRR", "fixed"), ("#116d7c", "#bd531b", "#6854a1")):
            data = sorted(
                (x for x in policy if x["topology"] == top and x["policy"] == rule),
                key=lambda x: x["pressure"],
            )
            for ax, k, label in zip(
                axes[:, col],
                ("dma_rate", "cpu_p99"),
                ("DMA payload (B/cycle)", "CVA6 P99 (cycles)"),
            ):
                valid = [x for x in data if x[k] is not None]
                ax.plot(
                    [x["pressure"] for x in valid],
                    [x[k] for x in valid],
                    "o-",
                    label=rule,
                    color=color,
                )
                ax.set_xticks([0, 10, 25, 50])
                ax.set(xlabel="Offered load (% of 16 B/cycle)", ylabel=label)
                ax.grid(alpha=0.2)
        axes[0, col].set_title(top)
    axes[0, 0].legend(fontsize=8)
    save_svg(fig, run.figures / "14_throughput_latency.svg")

    def table(group):
        lines = [
            "|编号|拓扑|DMA / DDR bit|策略|DMA B/周期|利用率|CPU P95 / P99|最长等待|超期段|最忙链路|",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for r in group:
            lines.append(
                f"|{r['case_id']}|{r['topology']}|{r['dma']} / {r['ddr']}|{r['policy']}|{r['dma_rate']:.3f}|{r['utilization']:.2%}|{r['cpu_p95']} / {r['cpu_p99']}|{r['cpu_max_wait']}|{r['deadline_misses']}|{r['max_channel']} {r['max_occupancy']:.1%}|"
            )
        return "\n".join(lines)

    def group(axis):
        return [r for r in rows if r["axis"] == axis]

    matched = group("matched")
    best = max(matched, key=lambda r: r["utilization"])
    fastest = min(matched, key=lambda r: r["cpu_p99"])
    sensitivity = []
    for m in matched:
        top = m["topology"]

        def points(axis):
            return sorted(
                [m] + [r for r in group(axis) if r["topology"] == top], key=lambda x: x[axis]
            )

        od = " / ".join(f"{x['utilization']:.1%}" for x in points("outstanding"))
        lat = " / ".join(f"{x['utilization']:.1%}" for x in points("latency"))
        solo = next(x for x in group("directed") if x["topology"] == top and x["scenario"] == "dma")
        three = next(
            x for x in group("directed") if x["topology"] == top and x["scenario"] == "three"
        )
        sensitivity.append(
            f"|{top}|{od}|{lat}|{solo['dma_rate']:.2f}|{three['dma_rate']:.2f}|{three['cpu_p99']}|"
        )
    sweep = "\n".join(sensitivity)
    rid = run.id
    base = f"../../results/{rid}"
    text = f"""# 第 14 步 · AXI 互联与仲裁对比

**同参数结果**　DMA 与 DDR 均为 256 bit，RR，背景压力 25% 时，{best['topology']} 的整层利用率最高，为 {best['utilization']:.2%}。{fastest['topology']} 的 CVA6 P99 最低，为 {fastest['cpu_p99']} 周期。以下为 Python 事务级估算，未进行最终选型。

## 三种路径

核对 /home/robe/npu_vme/ara 的 ara_system.sv 中 i_ariane_axi_dwc、i_system_mux 和 ara_soc.sv 中 i_soc_xbar。[接入规划](../../../../plan/NPU_DMA设计要点.md)中的 SPM 和 DMA_CFG 是候选扩展。三者都保留 CVA6 64→128 bit 转换、VLSU 128 bit、系统口访问外设和经 AXI-Lite 桥配置 DMA_CFG 的路径。图中数字为 bit。配置与外设不产生背景流量。

```text
T1  CVA6 64→128 ┐
    VLSU 128 ───┴→ system_mux 128 ─┐
    DMA 外存 / 本地 → 128 ──────────┴→ XBAR 128 ┬→ 转换 → DDR
                                              └→ SPM

T2  CVA6 64→128 ┐
    VLSU 128 ───┴→ system_mux 128→256 ┐
    DMA 外存 / 本地 → 256 ─────────────┴→ XBAR 256 ┬→ 转换 → DDR
                                                 └→ SPM

T3  CVA6 64→128 ┐
    VLSU 128 ───┴→ system_mux 128 → XBAR 128 ┬→ 转换 → DDR MUX ← DMA 外存
                                           └→ SPM 局部互联 ← DMA 本地
```

## 相同负载与宽度

沿用 [13 布局]({base}/13_layout.csv) 和 [时序]({base}/13_timing.csv) p0055，1024³、8×8、P_K=2、64×64×128、TE32、A、222、128 KiB、4×128 bit 1RW 按字交织。先列 256 bit，再列 128 与 512 bit 同宽对照。T3 128 bit DMA 为窄通路对照。每行 16 拍上限、读写各 4 笔、DDR 首拍等待 50 周期、25% 背景。最长等待为 CPU 到达至获准进入的最大周期，端到端最大延迟另见 cpu_max。

{table(matched+group('equal128')+group('equal512'))}

![吞吐与延迟](../../figures/{rid}/14_throughput_latency.svg)

## 在途深度与延迟

单变量列固定同参数基线，按标题顺序列整层利用率。定向列为同一对双向 DMA 搬移，一组独跑，另一组叠加 CPU 和 VLSU 的 DDR 请求。定向吞吐分母包含全部背景请求排空时间，不能直接当作 DMA 忙时速率。

|拓扑|在途 1 / 2 / 4 / 8 / 16|读等待 20 / 50 / 100 / 200|DMA 独跑|三方 DMA|三方 CPU P99|
|---|---|---|---|---|---|
{sweep}

## 高压与反例

固定 256 bit，背景 50%。有限回放最终排空不证明持续过载下不会饥饿。arb_max 为单个仲裁器观察到的最长连续候选等待，CPU 延迟还包括到达排队、转换和响应。

{table(sorted([r for r in policy if r['pressure']==50],key=lambda r:r['topology']))}

失败样本 p0208 为 1024×1024×256、16×16、P_K=2、TE64、128×128×32。三种路径均按原布局复核。

{table(group('failure'))}

## 建模口径与覆盖

- 每个输出块按第 13 步的槽所有权与指令组切分。首段预取、计算同时预取下一段并排空前块、最终写回和排空均进入时间线。每阶段等待请求及响应清空后才交接，仅复用输入与到达序列完全相同的空队列阶段。累计期限为已完成 MAC / (0.8 D²P_K)。关闭新增互联时重跑第 13 步，周期与超期段分别为 {checks['bypass']}。
- 地址端 AR、AW 分开，DDR、SPM 的 R、W 目标端独立，系统 R/W 分别共享给 CPU 和 VLSU。T3 本地双入口只在 Bank 争用。数据按物理拍授权，DDR 控制器按突发锁定，方向切换 2 周期，读地址后等待设定延迟，连续服务至多每周期一拍且控制器上限 32 B/周期，写末拍后等待 8 周期再仲裁 B。固定优先级 DMA、VLSU、CPU，WRR 同序 2、2、1，RR 各 1。
- 按源、方向、局部 ID 跟踪。DMA 读写各自独立配额，读在外存口末拍后释放，写从搬出预留至 B。DMA 双向共用 8192 B 缓冲，整突发预留。SPM 每流 8 个在途字，两片输入缓冲。转换器采用突发缓存后转发，各级有效字节与实际拍数分开计。VLSU 同一输入片同行相邻 16 B 可合至 32 B，系统口仍限每拍 16 B。无额外效率乘数。
- CPU 参考带宽 16 B/周期，0%、10%、25%、50% 对应无流量或每 40、16、8 周期到达一笔 64 B 请求，读概率 75%，种子 1426，读写各 16 笔。每个计算段按理想计算时长生成相同有限序列，段末排空，等待期间不追加到达。定向三方用例另加 VLSU 每 8 周期一笔 64 B DDR 读。单源和三方为独立定向窗口，整层字段留空。DMA 定向双向各 8190 B，从页尾前 16 B 发起，检查短突发与跨页。常规分块按行切分，长突发收益可能受行长限制。
- 先做单源和并发，再做同参数、单变量及仲裁×负载、突发×在途和高延迟边界复核。计划 {checks['planned']}，实际 {checks['actual']}，未覆盖 0。整层 {checks['gemm']} 项，未达 80% 共 {checks['failed80']} 项。路径上界取峰值、DMA 单向与合计、VLSU 及含背景 DDR 上界的最小值。max_channel 仅表示占用最高，可能有并列。DMA 只计一次有效载荷，DDR、SPM 分别计有效量和总线字节。没有 CPU 请求时延迟留空。
- [完整结果]({base}/14_topologies.csv) 记录实际通路与转换宽度，路径列按写方向列出字节宽度，读反向。occ 为占用比例，beats 为拍数，valid 为有效字节。[仲裁对照]({base}/14_arbitration.csv) 取其中 36 点。[轨迹]({base}/14_trace.csv) 仅保留同参数整层代表段及三方定向样本。[配置]({base}/14_config.yaml)、[测试]({base}/14_tests.txt) {run.record['tests']['summary']}、[命令和哈希]({base}/14_manifest.json)。
- 尚需校准真实 DDR 调度、宽度转换合拍、各级缓存深度、CPU 连续负载与延迟预算。仿真核对有效字节与归属，未验证数值内容、AXI 协议或 RTL。下一步输入为本轮 11–14 的配置、候选、轨迹和覆盖记录。未执行第 15 步。
"""
    (run.reports / "14_AXI互联与仲裁.md").write_text(text)
