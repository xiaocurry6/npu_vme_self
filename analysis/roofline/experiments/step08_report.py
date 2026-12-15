"""Only per-layer summaries and one compact representative timeline are persisted."""


def figure(stages, path):
    from matplotlib.figure import Figure
    from matplotlib import rc_context

    with rc_context({"svg.fonttype": "none", "svg.hashsalt": "step08"}):
        fig = Figure(figsize=(12, 4.8))
        ax, detail = fig.subplots(2, 1)
        fig.subplots_adjust(top=0.79, bottom=0.15, hspace=0.92, left=0.13, right=0.95)
        fig.suptitle(
            "4 × 64-bit 1RW   /   contiguous Ping–Pong   /   shared DMA budget",
            weight="bold",
            fontsize=15,
        )
        first = [x for x in stages if x["block"] < 2]
        for s in first:
            col = {"startup": "#df8837", "segment": "#157875", "store": "#715696"}[s["phase"]]
            ax.barh(
                0, s["end"] - s["start"], left=s["start"], color=col, edgecolor="white", height=0.6
            )
            if s["phase"] == "segment":
                ax.text(
                    (s["start"] + s["end"]) / 2,
                    0,
                    str(s["epoch"]),
                    color="white",
                    ha="center",
                    va="center",
                )
        ax.set_xlim(0, first[-1]["end"])
        ax.set_yticks([0], ["First two blocks"])
        ax.set_xlabel("Cycle    /    orange: startup     green: K segment (ID)     violet: C store")
        segs = [s for s in first if s["phase"] == "segment"]
        for i, (k, label, color) in enumerate(
            [
                ("compute", "Array active", "#157875"),
                ("wait", "Input wait", "#d48038"),
                ("tail", "Outstanding DMA", "#715696"),
            ]
        ):
            detail.bar(
                [s["epoch"] for s in segs],
                [s[k] for s in segs],
                bottom=[sum(s[j] for j in ["compute", "wait", "tail"][:i]) for s in segs],
                label=label,
                color=color,
            )
        detail.set_xticks(range(len(segs)))
        detail.set_ylabel("Cycles")
        detail.set_xlabel("K segment ID   /   cycle totals within each segment")
        detail.legend(ncol=3, loc="lower center", bbox_to_anchor=(0.5, 1.01), frameon=False)
        for a in [ax, detail]:
            a.spines[:].set_visible(False)
            a.tick_params(length=0, pad=6)
        fig.savefig(path, metadata={"Date": None})


def render(run, rows, timeline, passed):
    figure(timeline, run.figures / "08_timeline.svg")
    data = {r["case_id"]: r for r in rows}
    chosen = [r for r in rows if not r["no_conflict"] and r["mode"] == "concurrent"]
    table = []
    for r in chosen:
        table.append(
            f"| {r['label']} | {r['cycles']:,} | {r['baseline_cycles']:,} | {r['extra_cycles']:,} | {r['utilization']:.2%} | {r['conflict_rate']:.2%} | {r['busy_fraction']:.2%} | {r['deadline_misses']} |"
        )
    f = f"../../results/{run.id}"
    text = f"""# 第 08 步 · 冲突与双缓冲时序

**验收{'通过' if passed else '未通过'}** · {run.id} · Python 周期模拟，尚无 RTL 实测校准。

固定 1024³ FP16→FP32、D=8、P_K=2、TE=32、方案 A、80% 目标。最明确的收益来自 A/B 预取。64×64×32、64 KiB、2×256 bit 1RW 下，111 的利用率为 {chosen[0]['utilization']:.2%}，221 和 222 均为 {chosen[1]['utilization']:.2%}。本调度在下一输出块的计算期搬完上一块 C，单份 C 也能在下次写入前释放。不能据此推断所有调度都能省掉第二份 C。

## 整层结果

下表使用允许并发的 DMA 队列。周期差为实际端口与同条件无冲突端口的整层完成时间之差。冲突率只数曾因端口竞争等待的不同字请求。忙碌率是最忙的物理端口授权次数除以整层周期，1R1W 分方向统计。末列为超过累计目标预算的 K 段数。

| 算例 | 周期 | 无冲突周期 | 额外周期 | 利用率 | 冲突率 | 忙碌率 | 超期段 |
|---|---:|---:|---:|---:|---:|---:|---:|
{chr(10).join(table)}

- single、ab_double、double 分别采用 111、221、222。tail 在 double 原槽上运行 127×125×67，覆盖非整行、末段和 tk=1。其他对照固定 64×64×128、222 和 128 KiB。
- one_rw、one_split 是 256 bit 单 Bank 1RW、1R1W。two 和 four 采用上步建议的 2×128、4×64 全局交织偏移布局。padded 是 4×128 行尾加一字的对照。完整配置和父编号见[时序表]({f}/08_timing.csv)。
- concentrated 与 grouped 固定 4×64 bit，仅改变组内放置。连续放置额外 {data['concentrated_concurrent_banks']['extra_cycles']:,} 周期，组内交织额外 {data['grouped_concurrent_banks']['extra_cycles']:,} 周期。组内交织仍有 {data['grouped_concurrent_banks']['conflicts']:,} 个字请求遇到竞争，等待被重叠工作隐藏。第 07 步的均摊窗口不等于本次实际发起时刻。
- DMA 串行与并发对照共享 8 B/周期预算。二者整层耗时相同的算例有 {sum(x['cycles']==data[x['label']+'_serial_banks']['cycles'] for x in chosen)} 个。grouped 串行模式冲突率为 {data['grouped_serial_banks']['conflict_rate']:.2%}。队列交错会改变请求碰撞时刻。

![首次搬入、两个输出块与分段周期](../../figures/{run.id}/08_timeline.svg)

图示 concentrated 的并发模式。上图横轴为绝对周期，下图按段统计周期组成，实际计算和等待可能交替出现。完整层还包括最后一次搬出。

## 输入与建模假设

核验同轮 04–07 运行清单、配置和[布局]({f}/07_layout.csv)、[槽地址]({f}/07_slots.csv)、[窗口事件]({f}/07_events.csv)。依照[计划](../../../../plan/GEMM_Roofline分析计划.md) §6.3 和 §7.3 第 08 步按当前合法地址重新生成矩形请求。输入为 K×M、K×N，C 为 M×N。只使用常驻四 tile 内的代表点。K 段长度和 block 交接按实际尺寸生成。输出只写一次。所有槽按逻辑所有者申请、检查及释放，发生未释放覆盖或过期使用时中止。

- 输入首段先搬入，双输入槽在计算本段时预取下段，允许跨输出块。单输入槽在每段前串行搬入。Ara 按 tk≤2 切片逐行装载 A、B，按实际返回推进计算。假定能保留两片输入，按 02 指令形状计理想计算周期。当前切片读取完成且前片算完才启动。末段完成后 Ara 串行写 C。上一块 C 按下一块各段 K 进度分摊整行搬出，尾块单独排空。采用整段屏障，所有请求完成才进入下一阶段。空队列处重置轮转和节拍相位，因此相同形状、槽号和请求集合的确定性阶段可直接复用计算结果。
- 每笔至多 16 B，DMA 每两周期有一笔总配额，包括短拍。serial 先搬入，完成后再搬出。concurrent 在两个独立队列间交替分配配额，允许多个请求在途。Ara 每周期一笔。每流上限 8 个在途字请求，跨字整笔入队，支持局部写。独立 Bank 并行，端口按流轮转，流内 FIFO，同址按序。读返回及写可见均假设授权后一拍。无冲突对照取消端口争用，保留同址顺序、依赖、队列和源限制。
- port_lb 是各阶段数据充分就绪时最忙端口所需周期之和，source_lb 是相同阶段的发起下界。两者不能直接相加。source_hold、queue_hold 和 slice_hold 分别累计 DMA 配额等待、队列反压和切片占满的流周期。word_wait 为累积字请求等待，均可能重叠。input_wait 是阵列等输入周期，prefetch_drain_tail 是段内计算已结束却仍需等传输的周期。steady 为第二个输出块的分段和存储周期。整层用时包含首次搬入、单槽串行载入、分段、写回及最终排空。利用率为 MNK/(128×总周期)。
- 阶段截止时间按从零累计的有效 MAC/102.4 标记。首次预取相对理想零启动，写回与排空沿用累计块预算。超期保留并继续执行。整层目标单独判定。轨迹仅保留代表点首两块的选段开头和各流最后一笔，以及最终排空样本，每行一条字请求，cycle 为发起周期，ready 为到达发起队首且满足切片条件的周期。
- 未验证输入缓冲、段屏障、搬出分配、读延迟、DMA 持续带宽、同址语义、队列深度和存储可见性。没有模拟完整 AXI 或 Ara RTL。未运行第 09–10 步。

## 校验与复现

[配置]({f}/08_config.yaml) · [抽样轨迹]({f}/08_trace.csv) · [测试]({f}/08_tests.txt) · [清单]({f}/08_manifest.json)

在 analysis/roofline 运行，已有结果只需末行复核。测试结果为 {run.record['tests']['summary']}。短序列检查双读、并行、同址、跨字、反压、提前覆盖及一 MAC 手算。逐层检查有效字节、字请求、全部返回、时间分解和成对差值。后续敏感性实验需使用本轮参数、布局、周期结果及计划中的负载范围。

```bash
{run.record['command']}
{run.record['tests']['command']}
ROOFLINE_RUN_ID={run.id} python3 -m pytest -q tests/test_step08.py
```
"""
    (run.reports / "08_冲突与双缓冲时序.md").write_text(text, encoding="utf-8")
