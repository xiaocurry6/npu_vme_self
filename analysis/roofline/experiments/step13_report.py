"""Compact review of paired SRAM simulations."""
from collections import Counter
from matplotlib.figure import Figure
from matplotlib.patches import Patch
from experiments.plots import save_svg


def chart(path, lines, index):
    fig = Figure(figsize=(12, 6), layout="constrained")
    top, bot = fig.subplots(2, 1, gridspec_kw={"height_ratios": [1, 1.15]})
    colors = {
        "startup": "#e4a348",
        "compute": "#167c77",
        "input_wait": "#385780",
        "tail": "#b65243",
        "store": "#9060a2",
    }
    for j, (cid, seq) in enumerate(lines.items()):
        for e in seq:
            if e["block"] >= 2:
                continue
            left = e["start"]
            if e["phase"] == "segment":
                for field, key in [
                    ("wait", "input_wait"),
                    ("compute", "compute"),
                    ("tail", "tail"),
                ]:
                    top.barh(j, e[field], left=left, height=0.58, color=colors[key])
                    left += e[field]
                top.axvline(e["end"], ymin=(j + 0.2) / 3, ymax=(j + 0.8) / 3, color="white", lw=0.8)
            else:
                top.barh(j, e["end"] - left, left=left, height=0.58, color=colors[e["phase"]])
    top.set_yticks(
        range(len(lines)),
        [f"{k}  {index[k]['policy']}  {index[k]['dma_available']:g} B/cycle" for k in lines],
    )
    top.set(
        title="FP16    /    8 × 8, PK 2    ·    first two output blocks, cycles grouped inside each segment",
        xlabel="Cycles",
        ylim=(-0.5, 2.5),
    )
    top.legend(
        handles=[Patch(color=c, label=k) for k, c in colors.items()],
        ncol=5,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.11),
    )
    group = [
        r
        for r in index.values()
        if r["axis"] == "width" and r["policy"] == "striped" and r["variant"] == "base"
    ]
    for i, width in enumerate((16, 32, 64)):
        series = [r for r in group if r["dma_beat_B"] == width]
        bot.bar(
            [j + 0.24 * (i - 1) for j in range(len(series))],
            [r["extra_cycles"] for r in series],
            width=0.23,
            color=["#385780", "#167c77", "#e4a348"][i],
            label=f"DMA {width} B",
        )
    bot.set_xticks(range(len(series)), [f"{r['banks']} × {r['word_bits']} bit" for r in series])
    bot.set(
        ylabel="Real minus ideal (cycles)",
        title="Whole-layer port penalty    ·    striped, zero offset    ·    13_timing.csv",
    )
    bot.legend(ncol=3)
    bot.axhline(0, color="#556575", lw=0.8)
    save_svg(fig, path)


def publish(run, results, lines, checks):
    real = [r for r in results if r["status"] == "simulated"]
    idx = {r["case_id"]: r for r in real}
    chart(run.figures / "13_timeline.svg", lines, idx)
    main = [r for r in real if r["axis"] == "width"]

    def get(**criteria):
        return [r for r in real if all(r[k] == v for k, v in criteria.items())]

    def table(records):
        text = [
            "|编号 / 来源|组织|布局|DMA / VLSU 配额|实际 / 理想周期|增量|利用率|持续 DMA / VLSU|超期段|",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for x in records:
            text.append(
                f"|{x['case_id']} / {x['parent_case_id']}|{x['banks']}×{x['word_bits']}|{x['policy']} {x['variant']}|{x['dma_available']:g} / {x['vlsu_available']:g}|{x['cycles']} / {x['ideal_cycles']}|{x['extra_cycles']}|{x['utilization']:.2%}|{x['dma_rate']:.2f} / {x['vlsu_rate']:.2f}|{x['deadline_misses']}|"
            )
        return "\n".join(text)

    best = min(main, key=lambda r: (r["cycles"], r["deadline_misses"], r["banks"], r["word_bits"]))
    (compat,) = get(axis="compat")
    (four,) = get(axis="four")
    fixed = get(axis="width", banks=4, word_bits=128, variant="base", policy="striped")
    critical = [
        min(get(axis="candidate", parent_case_id=k), key=lambda x: x["cycles"])
        for k in ("j14130", "j14125", "j30102")
    ]
    rdir = f"../../results/{run.id}"
    txt = f"""# 第 13 步 · SPM 并发与双缓冲

**兼容模式**复现 9,179,168 周期、4 个累计超期段，最迟超 {compat['max_late']:g} 周期。FP16 1024³、8×8、P_K=2、64×64×128、TE32、222，128 KiB、2×128 bit 1RW、按字轮转且 B 偏移 16 B。整层利用率 {compat['utilization']:.2%}。若每段均为硬期限，该点未满足。

## 同分块对比

首两行分别为第一轮 08 与 09 的硬件对照，随后固定 4×128 bit、零偏移条带，只改变 DMA 拍宽。带宽均为 B/周期，字长为 bit。无冲突列保留排队、依赖、源节拍和返回延迟。

{table([compat,four,*fixed])}

同一主分块的 162 个组合中，{best['case_id']} 用时最短之一，{best['banks']}×{best['word_bits']} bit、{best['policy']} {best['variant']}、DMA {best['dma_beat_B']} B，{best['cycles']:,} 周期，利用率 {best['utilization']:.2%}，超期 {best['deadline_misses']} 段。共 {sum(r['cycles']==best['cycles'] for r in main)} 个点同周期。未使用面积或功耗排序。

![两个输出块与整层端口代价](../../figures/{run.id}/13_timeline.svg)

上图段边界为模拟时刻，段内等待和计算按总时长聚合。下图比较零偏移按字交织的真实与理想端口。以下固定 DMA 32 B、4×128 bit，比较布局、B 偏移和行填充。

{table(get(axis="width",banks=4,word_bits=128,dma_beat_B=32))}

## 16×16、P_K=2 与分数配额

前三行分别为 1024³ 全双缓冲 256 KiB、仅 A/B 双缓冲 128 KiB 和 K=256 全双缓冲 256 KiB 在本次同分块物理峰值对照中的最短时间。三者均为 128×128×32、TE64。其后为按第 12 步原效率运行的 4×128 bit 代表点，j13980 使用 85% VLSU。

{table(critical+get(axis="fractional"))}

此三组峰值对照有 {sum(r['target_met'] for r in critical)} 组整层达 80%，{sum(r['deadline_misses']==0 for r in critical)} 组全部段按时。解析下界未计入启动、逐段供数、存储与最终排空，不能代替整层周期。

## 覆盖与方法

- {run.id} 的 [12 候选]({rdir}/12_shortlist.csv)、[存活期及窗口]({rdir}/12_windows.csv) 与第一轮 {compat['base_run_id']} 的 06 端口、07 地址和 08 真实/无冲突时序为输入。以每块四类请求字节校验窗口，再从实际矩阵指令形状重建矩形访存。仅选择代表点，未穷举第 12 步全部记录。
- 计划 {checks['planned']}，实际配对模拟 {checks['simulated']} 组，Bank 深度溢出淘汰 {checks['overflow']}，仅解析评估 {checks['analytical_only']}，未归类 {checks['unaccounted']}。整层 80% 通过 {checks['met80']}，未通过 {checks['simulated']-checks['met80']}，全部 K 段按时 {checks['all_deadlines']}。未跑时序的编号为 {', '.join(r['parent_case_id'] for r in results if r['status']!='simulated')}。未支持 B 的部分和或 C 的跨组时序，超四块 tile 的 A 不可驻留。
- 主控 j07902 交叉 6 种组织、3 种布局、3 种变体与 3 种 DMA 宽度。另选两种 K、各阵列低容量、低带宽和接近边界的候选/反例。j14130、j14125、j30102 交叉全部组织与宽度，其他候选以 4×128 bit 条带作对照。width 与 candidate 取满拍以隔离端口能力，fractional 使用原配额，compat 与 four 为 DMA 8、VLSU 16。analytical_reason 只描述原 12 档位。各行 dma_available 与 vlsu_available 为本次实际设定。
- 每 Bank 深度为总字节数除以 Bank 数和字长字节数。槽按 A、C、B 排列。striped 在全部 Bank 按字轮转，grouped 按副本分半再轮转，pingpong 分半后先填满单 Bank。offset 令每组 B 额外偏移至少 16 B 的一个或多个整字，padded 每行加一字。高水位包含空隙及填充。1RW 每拍一字，字节写使能，读延迟和写可见各一周期。
- 每拍 VLSU 至多 16 B，DMA 搬入与排空交替共享一个配额。第 t 周期机会数为 floor((t+1)η)−floor(tη)，以全局周期保留小数相位，未用整拍作废。按行取连续有效字节，允许起址非整拍，尾拍占一次机会。未模拟外部总线拆拍。每流 8 个在途字，整拍入队，满则反压。各字独立轮转授权，同地址保持顺序。按拍内偏移收齐后完成，按输入片就绪启动计算。使用两片本地缓冲，片内复用，按 TE、D、P_K 和有效 tk 计周期。按空队列屏障和配额相位缓存重复阶段。未建模 VRF 争用。
- 预算为累计 MAC / (0.8 D²P_K)，在每段完成时检查。最终 C 写回与排空计入整层。实际与理想端口使用同一各源请求顺序、DMA 合并顺序和同地址依赖。每拍拆字数、读写量和整层 MAC 计时分别校验。模拟只验证事务、有效字节与顺序，不计算矩阵数值。

## 复核与交接

[布局表]({rdir}/13_layout.csv) 的 high_water_B 按 Bank 编号排列。[时序表]({rdir}/13_timing.csv) 按 layout_id 关联布局，parent_case_id 指向 12。word_wait 为累计等待字周期，queue_hold 为流反压周期之和。二者均可重叠。[逐字轨迹]({rdir}/13_trace.csv) 仅保留兼容点和 32 B DMA 下两种布局的代表阶段首拍及各流尾拍。issue、grant、complete、beat_complete 分别为发出、授权、字返回或写可见、整拍完成。小段轨迹用于复查，完整统计来自全层。

[测试记录]({rdir}/13_tests.txt) {run.record['tests']['summary']}。覆盖异 Bank 同拍、同 Bank 串行、乱序返回、跨字、尾拍、队列、地址深度、配额与提前覆盖。[配置]({rdir}/13_config.yaml) 和[清单]({rdir}/13_manifest.json) 保存输入和复现命令。下一步需要候选 SPM 端口与请求顺序、DDR 延迟、Burst、在途数及 CVA6 背景压力。未运行互联拓扑实验或 RTL。
"""
    (run.reports / "13_SPM并发与双缓冲.md").write_text(txt)
