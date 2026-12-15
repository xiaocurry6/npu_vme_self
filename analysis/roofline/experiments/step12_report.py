"""Analytical capacity and rate boundaries from the factored scan."""
from itertools import product
from matplotlib.figure import Figure
from experiments.plots import save_svg


def publish(run, rs, links, stats):
    caps = (64, 128, 256, 512)
    groups = {}
    for r in rs:
        if r["copies"] == "222" and r["min_bin_KiB"]:
            groups.setdefault((r["K"], r["D"], r["P_K"]), []).append(r)

    def candidates(g, cap):
        return [x for x in groups[g] if x["min_bin_KiB"] <= cap]

    def best(pool, metric):
        return min(
            pool,
            key=lambda x: (x[metric], x["spm_reserved_B"], x["dma_req"], x["TE"], x["case_id"]),
        )

    def dma_min(pool):
        valid = [r for r in pool if int(r["pass80_mask"], 16) >> 35]
        return best(valid, "dma_req") if valid else None

    fig = Figure(figsize=(11, 7), layout="constrained")
    fig.suptitle(
        "FP16    /    80% analytical bounds    ·    222    ·    12_scan.csv", weight="bold"
    )
    for axes, K in zip(fig.subplots(2, 2), (1024, 256)):
        for d, pk in product((8, 16), (1, 2)):
            g = (K, d, pk)
            pools = [candidates(g, c) for c in caps]
            values = [best(p, "vlsu_req")["vlsu_req"] for p in pools]
            minima = [dma_min(p) for p in pools]
            label = f"D{d} / PK{pk}"
            axes[0].plot(list(map(str, caps)), values, "o-", label=label)
            axes[1].plot(
                list(map(str, caps)),
                [r["dma_req"] if r else float("nan") for r in minima],
                "o-",
                label=label,
            )
        for ax, title in zip(axes, ("Minimum serial VLSU", "Minimum DMA at VLSU = 16")):
            ax.set(
                title=f"K = {K}    ·    {title}",
                xlabel="SPM capacity (KiB)",
                ylabel="B/cycle",
                ylim=(0, 35),
            )
            ax.grid(alpha=0.25)
        axes[0].axhline(16, ls="--", color="#595959")
    fig.axes[0].legend(ncol=2, fontsize=8)
    fig.supxlabel(
        "Dashed line: physical VLSU limit. Missing DMA points: no feasible tiling at this limit.",
        fontsize=10,
    )
    save_svg(fig, run.figures / "12_tiling.svg")
    res = f"../../results/{run.id}"
    lines = [
        f"""# 第 12 步 · 阵列与分块联合选型

**FP16、1024³、16×16、P_K=2 的 80% 候选**采用 128×128×32、策略 A、TE64。DMA 与串行 VLSU 各需 14.4 B/周期。全双缓冲需 160 KiB，最小扫描档为 256 KiB。仅 A/B 双缓冲需 96 KiB，可放入 128 KiB，C 的写回与复用期限待验证。TE 从 32 增至 64 时矩阵 tile 存储从 16 增至 64 KiB，独立于 SPM。TE32 下同一输出块需 16 块 tile，策略 A 无法驻留。

## 相同分块与独立优化

基线来自 [11 带宽表]({res}/11_bandwidth.csv) 和第一轮 {rs[0]['base_run_id']} 的 02 指令形状、03 搬移与存活期、04 请求及 05 分块。对照 64×64×128、TE32、A、222 复现 s063056 的 96 KiB、装载 6.4 与存储 0.4 B/周期。另一 64³ 分块占 64 KiB，平均需求相同。下表固定 80%、222 和 VLSU 16 B/周期，带宽单位 B/周期。各容量格为最低 DMA 需求与扫描编号。无解时给出最低 VLSU 需求超出 16 的差额。最后一列固定 DMA 8，给出最小逻辑 KiB 和可容纳的最小档。

|K|D / P_K|固定分块 DMA = VLSU|64 KiB|128 KiB|256 KiB|512 KiB|DMA 8 下占用 / 档|
|---|---|---|---|---|---|---|---|"""
    ]
    for g, pool in groups.items():
        K, d, pk = g
        fixed = next(
            r
            for r in pool
            if (r["M_b"], r["N_b"], r["K_b"], r["TE"], r["strategy"]) == (64, 64, 128, 32, "A")
        )
        cells = []
        for cap in caps:
            fits = candidates(g, cap)
            r = dma_min(fits)
            cells.append(
                f"{r['dma_req']:g} {r['case_id']}"
                if r
                else f"VLSU 差 {best(fits,'vlsu_req')['vlsu_req']-16:g}"
            )
        ok = [x for x in pool if int(x["pass80_mask"], 16) >> 24 & 1]
        if ok:
            r = best(ok, "spm_reserved_B")
            need = f"{r['spm_reserved_B']/1024:g} / {r['min_bin_KiB']}"
        else:
            r = dma_min(pool)
            need = f"DMA 差 {r['dma_req']-8:g}" if r else "VLSU 超限"
        lines.append(f"|{K}|{d} / {pk}|{fixed['dma_req']:g}|{'|'.join(cells)}|{need}|")
    lines.append(
        f"""
![分块与容量边界](../../figures/{run.id}/12_tiling.svg)

16×16/1 在 1024³ 下，128 与 256 KiB 档的最低 VLSU 效率分别为 65% 和 45%，K=256 时为 80% 和 60%。16×16/2 在 1024³ 下，128 KiB 全双缓冲最少需 20.8，差 4.8。256 KiB 档要求 VLSU 至少 90%，扫描中仅 100% 档通过。DMA 128 bit 需 90%，256 bit 需 45%，512 bit 需 22.5%。同一分块 K=256 时写回占比上升，最少需 19.2，差 3.2。即使容量增至 512 KiB 也无法消除。

## 流量与容量复核

固定 1024³，取单个 128×128×128 分块沿完整 K 累加，TE32。策略 B 的 8 段产生 7 次部分和写回及恢复，各 448 KiB，DMA 为 576 KiB。策略 C 按 2×2 子块组完成完整 K，不回存部分和。无面板保留时跨组重复装载，DMA 为 1088 KiB。保留完整 A/B 时 DMA 降到 576 KiB，VLSU 仍需读 1024 KiB 输入，全双缓冲占 1152 KiB，超过最大容量档。输出块之间独立搬移，未假设跨块命中。

按执行顺序生成完整块的 DMA 事件、矩形请求和槽复用，乘输出块数量得整层字节数。所有扫描尺寸整除，尾块另用 65×63×257 验证有效元素计数。指令在 TE 和 KMAX 截断，四块矩阵 tile、LMUL=1、8/KMAX 行距和不重叠源寄存器分别检查。VRF 采用局部保留，计整 lane 字读取及输入写入，峰值 256 B/周期。SPM 仅沿用 05 的 256 B/周期理想筛选上界，实际 Bank 组织待验证。

目标吞吐 uD²P_K，预算 F/(uD²P_K)，需求为字节数除以预算。各资源上界为 F×可用速率/字节数，取最小值。DMA 合计搬入搬出，VLSU 串行合计读写。按 80% 筛选，100% 只作理论边界。单缓冲、221 和 222 的平均需求相同，交接窗口不同。平均通过不能保证逐段按时。

## 覆盖与复现

- FP16 两种负载 × 4 阵列 × 64 种分块 × 3 种 TE × 4 种策略及保留组合 × 3 种缓冲 × 36 个带宽点 × 4 档容量。计划 {stats['planned']:,}，实际 {stats['actual']:,}，80% 通过 {stats['passed80']:,}，淘汰 {stats['failed80']:,}，未覆盖 0。100% 上界通过 {stats['passed100']:,}。另有 {stats['precision_checks']:,} 条其他精度复核，BF16 取 1/2、INT8 取 1/2/4、FP32 取 1。
- [扫描表]({res}/12_scan.csv) 共 {len(rs):,} 行。相同几何与供数结果复用。[配置]({res}/12_config.yaml) 的 bands 按 VLSU 效率、DMA 位宽、DMA 效率排列。十六进制 mask 从最低位起对应第 0–35 档。容量需另满足 0 < min_bin_KiB ≤ 所选档，0 表示无可用档。dma_roof_vector 按 12 种 DMA 组合排列，vlsu_roof_vector 按三档效率排列。req 为 80% 的 B/周期，100% 乘 1.25。roof 单位 MAC/周期。1024³ 的 base_case_id 指向 05 同分块原始编号，K=256 引用 11 的原始硬件对照。
- [候选表]({res}/12_shortlist.csv) 按 parent_case_id 回查扫描表。step11_case_id 标识带宽来源。222 按每档链路最小占用、各容量最低 DMA 与最近失败点去重。另有固定分块、策略反例和最快链路的 111/221 低带宽点。selection 标记入选来源，role 区分同分块缓冲或精度对照。reason 为空表示通过平均必要条件。对照行须独立检查 reason。
- [窗口表]({res}/12_windows.csv) 按 trace_id 共用相同几何和字节宽度的请求。半开区间 live_from 至 live_until 为槽中数据从首次请求至最后使用的跨度。start_tick、end_tick 乘候选 cycles_per_tick80 得周期边界，差值为请求预算。222 记录三块以覆盖槽回绕，111 和 221 用一块周期模板，负时刻表示上块预取。首段预取、计算、部分和、最终写回与排空按 phase 区分。window_risk 表示所设窗口内平均供给不足，需调整调度或复核时序。
- [测试]({res}/12_tests.txt) {run.record['tests']['summary']}。已核对 11 固定基线两档目标、第一轮同分块工作集和 DMA、请求流量与槽内边界。[清单]({res}/12_manifest.json) 记录命令和哈希。全部为解析估算。未模拟端口争用、对齐开销、交接完成时间或 RTL。第 13 步需本轮候选和窗口、首轮 06–08 布局、端口及配对时序。
"""
    )
    (run.reports / "12_阵列与分块联合选型.md").write_text("\n".join(lines))
