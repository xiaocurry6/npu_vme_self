"""Step 07 static layout diagnostics, read back from the exported tables."""
from collections import Counter
from experiments.common import read_csv

FOCUS = "s063056_c128_1RW_n4_w64"
LOCAL = "s116740_c128_1RW_n2_w128"


def plot(results, path):
    from matplotlib.figure import Figure

    rows = read_csv(results / "07_bank_usage.csv")
    examples = read_csv(results / "07_stride.csv")

    def values(prefix, field):
        return [float(x[field]) for x in rows if x["case_id"] == prefix]

    fig = Figure(figsize=(14, 5.1), facecolor="white")
    a, b, c = fig.subplots(1, 3)
    fig.subplots_adjust(left=0.055, right=0.986, top=0.705, bottom=0.225, wspace=0.31)
    ink, blue, green, rust = "#17364a", "#32628b", "#0c8076", "#bd5029"
    fig.text(
        0.034,
        0.9,
        "SPM layout    /    Bank selection, demand and capacity",
        fontsize=18,
        color=ink,
        weight="bold",
    )
    fig.text(
        0.034,
        0.825,
        "FP16 GEMM   ·   1024³   ·   128 KiB total SPM   ·   1RW per bank   ·   Static windows, no arbitration",
        fontsize=11,
        color=ink,
    )
    for ax, title in zip(
        (a, b, c),
        (
            "A row starts    /    4 × 128 bit",
            "Peak word rate    /    4 × 64 bit",
            "Bank footprint    /    2 × 128 bit",
        ),
    ):
        ax.set_title(title, loc="left", fontsize=12, weight="bold", color=ink, pad=13)
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=6, colors=ink)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#dee7eb")
    for variant, label, color, marker in [
        ("base", "128 B pitch", blue, "s"),
        ("padded", "144 B pitch", green, "o"),
    ]:
        v = [int(x["bank"]) for x in examples if x["variant"] == variant and x["slot"] == "A0"][:12]
        a.plot(
            range(12),
            v,
            label=label,
            color=color,
            marker=marker,
            ms=7 if variant == "base" else 5,
            lw=1.8,
        )
    a.set_xticks(range(0, 12, 2))
    a.set_yticks(range(4))
    a.set_ylim(-0.28, 3.35)
    a.set_ylabel("Bank")
    a.set_xlabel("Input row")
    for ax, data, labels, limit, step, unit in [
        (
            b,
            [
                values(FOCUS + "_" + p + "_base", "peak_ops_per_cycle")
                for p in ("pingpong", "grouped")
            ],
            ["Ping / Pong", "Group stripe"],
            1,
            0.2,
            "Word accesses / cycle",
        ),
        (
            c,
            [
                [x / 1024 for x in values(LOCAL + "_" + p + "_base", "high_water_B")]
                for p in ("pingpong", "striped")
            ],
            ["Ping / Pong", "Global stripe"],
            64,
            16,
            "KiB",
        ),
    ]:
        for vals, dx, color, label in zip(data, [-0.185, 0.185], [blue, green], labels):
            bars = ax.bar(
                [i + dx for i in range(len(vals))], vals, width=0.35, color=color, label=label
            )
            ax.bar_label(bars, fmt="%g", padding=4, fontsize=9, color=ink)
        ax.axhline(limit, color=rust, ls="--", lw=1.5)
        ax.set_xticks(range(len(vals)))
        ax.set_ylabel(unit)
        ax.set_xlabel("Bank")
        ax.set_ylim(0, max(map(max, data)) * 1.19)
        ax.set_yticks([step * i for i in range(1 + round(max(map(max, data)) / step))])
    for ax in (a, b, c):
        ax.legend(
            loc="upper center", bbox_to_anchor=(0.5, -0.22), frameon=False, ncol=2, fontsize=9
        )
    fig.savefig(path, dpi=140)


def render(run, cfg, passed):
    folder = run.results
    rows = read_csv(folder / "07_layout.csv")
    total = Counter(x["status"] for x in rows)
    fit = [r for r in rows if r["status"] == "static_fit"]
    local = sum(
        r["status"] == "overflow" and int(r["footprint_B"]) <= int(r["capacity_KiB"]) * 1024
        for r in rows
    )
    stats = []
    for policy in cfg["policies"]:
        counts = Counter(r["status"] for r in rows if r["policy"] == policy)
        stats.append(
            f"| {policy} | {sum(counts.values()):,} | {counts['overflow']:,} | {counts['pressure']:,} | {counts['static_fit']:,} |"
        )
    aligned = [r for r in fit if r["aligned"] == "True"]
    addresses = []
    for x in read_csv(folder / "07_slots.csv"):
        if x["case_id"] == cfg["reference"]["focus"] + "_striped_offset":
            addresses.append(
                "| "
                + " | ".join(
                    x[k]
                    for k in (
                        "slot",
                        "base_B",
                        "rows",
                        "stride_B",
                        "size_B",
                        "base_bank",
                        "base_row",
                    )
                )
                + " |"
            )
    compare = []
    for x in rows:
        if x["step06_case_id"] in (FOCUS, "s063056_c128_1RW_n2_w128") and x["suffix"] == "base":
            compare.append(
                f"| {x['banks']} × {x['word_bits']} | {x['policy']} | {int(x['max_high_water_B'])/1024:g} | {int(x['min_free_B'])/1024:g} | {float(x['peak_ops_per_cycle']):g} | {x['status']} |"
            )
    fig = run.figures / "07_layout.png"
    plot(folder, fig)
    base = f"../../results/{run.id}"
    test = run.record["tests"]
    doc = f"""# 第 07 步 · Bank 映射与容量复核

**验收{'通过' if passed else '未通过'}** · `{run.id}` · 整层存活区间枚举、物理字地址计算及窗口平均需求估算

## 先看会改变选择的结果

沿用第 06 步重点候选 **s063056**。1024³ FP16 → FP32，8×8 阵列，P_K=2，80% 目标，DMA 8 B/周期，方案 A，TE=32，64×64×128，全双缓冲，总容量 128 KiB。两种 32 B/周期的 1RW 组织采用全局按字交织均能通过静态检查。建议后续对比 `s063056_c128_1RW_n2_w128_striped_offset` 和 `s063056_c128_1RW_n4_w64_striped_offset2`，同时保留各自的 base 对照。

**4×64 bit 的连续分组存在局部压力。** Ping/Pong 下 Bank 0 同时承担 A0 读取和 C0 写回，Bank 2 有 A1 搬入与 C1 写回的重合窗口。最忙 Bank 需 1.2 次字访问/周期，超过单端口上限。组内交织降到 0.8，全局按字交织降到 0.6。保留三者用于检验实际调度。每个 16 B 请求在 64 bit 组织中需访问两个字，三块窗口共 104,448 个跨字请求。128 bit 组织中对齐的 16 B 请求只访问一个字。

![行首 Bank 分布、峰值窗口压力与局部容量](../../figures/{run.id}/{fig.name})

左图为 s063056 的 A0 同列行首，中央为该算例每个 Bank 各自最忙的窗口，右图为下述 s116740。虚线分别为 1 次字访问/周期和 64 KiB。

**总量足够仍会局部越界。** `s116740_c128_1RW_n2_w128_pingpong_base` 采用 128×128×32、221，A/B 每份各 8 KiB，C 单份 64 KiB。总占用 96 KiB，Bank 0 需要 80 KiB，超出 16 KiB，Bank 1 仅放 16 KiB。全局按字交织为各 48 KiB。独立放置 C 可将两者调整为 32 与 64 KiB，后一侧没有填充余量。

## 范围与校验

按[计划](../../../../plan/GEMM_Roofline分析计划.md) §4.3、§6.2、§7.2 和 §7.3 第 07 步，读取 [03 存活规则]({base}/03_config.yaml)、[05 分块]({base}/05_shortlist.csv)及[时间窗口]({base}/05_windows.csv)、[06 候选]({base}/06_candidates.csv)与[配置]({base}/06_config.yaml)。检查轮次、运行状态和输入摘要。原轮次跨日期继续使用。保留 06 的 primary 和 review 标记，未解除上游假设风险。

共 1,676 条 SRAM 候选，按 43 套分块、TE、策略和副本配置复用完整的存活记录。各候选都生成布局。所有适用的布局分别测试基准、B 基址移动一个字、每行末尾填充一个字。表中先判定越界，再检查窗口压力。布局数随适用范围不同，不能直接用通过数量判断优劣。

| 布局 | 总数 | 地址越界 | 容量满足但端口承压 | 静态通过 |
|---|---:|---:|---:|---:|
{chr(10).join(stats)}
| 合计 | {len(rows):,} | {total['overflow']:,} | {total['pressure']:,} | {total['static_fit']:,} |

越界中有 {local:,} 条的总空间需求不超过总容量。静态通过覆盖 {len(set(r['step06_case_id'] for r in fit)):,} 个 06 编号，其中 {len(set(r['step06_case_id'] for r in fit if r['priority']=='primary'))} 个来自 primary。通过表示给定放置与均摊窗口下未发现越界或平均过载。不能据此认定无冲突、达到目标利用率或完成时序闭合。

## 布局与地址复现

1. 按 03 的 DMA 顺序重新枚举整层分配与释放，区间为 [alloc_epoch, release_epoch)，同一边界先释放再分配。各槽固定预留，按 A、C、B 顺序打包，以便只调整末尾的 B。间隙计入地址上界。每个 Bank 通过全部槽的物理字行区间验证无重叠，再对每种存活集合统计同时占用峰值。高水位按最后占用字的下一行乘字节数，超过 Bank 容量即淘汰。越界行仅为诊断，禁止回绕复用。
2. striped 在全部 Bank 上按字交织。pingpong 按副本号选低半或高半组，组内按 Bank 顺序连续放置，填满一个再用下一个。grouped 同样选组，组内按字交织。separate_c 将低半组分给 A/B，高半组分给 C，组内均按字交织。单 Bank 只做全局布局，111 不做 Ping/Pong 或 grouped。两 Bank 双组每组只有一个 Bank，保留两种相同映射作为校验。
3. 设字长 w B，组起始 Bank f，组宽 g，Bank 深度 H 字。槽的逻辑基址为 f×H×w + local_base_B。对于第 i 行、行内第 j 字节，用 local_base_B + i×stride_B + j 除以 w，商为 q，余数为字内偏移。交织对应 Bank f + q mod g、行号 floor(q/g)。连续分组对应 Bank f + floor(q/H)、行号 q mod H，仅对 q < gH 的有效放置成立。组外地址一律淘汰。
4. 对齐到整字后，padded 为所有槽的每一行增加 w B，包括末行。offset 仅在各包含 B 的组中，在首份 B 前留一个字。单个请求跨字时按实际字边界拆分。沿用上步的 16 B 请求假设，每笔独立，不跨请求合并。256 bit 字上每笔写只覆盖半字，假定可字节写。未假定实际硬件能合并请求。

**行首对齐另列。** 第 05 步沿用 16 B 行首对齐。64 bit 组织只移动或填充一个字时，部分行首偏离该假设，按行首重新起算 16 B 逻辑请求得到的压力仅供比较。此类布局须重新核对 Ara 拆拍及有效字节。另加 offset2 对照，将 B 移动两个 8 B 字。在 4×64 bit 全局交织下，A0 和 B0 起始 Bank 相差两个，16 B 行首对齐仍成立。全部 static_fit 中 {len(aligned):,} 条保持对齐，其中 {sum(x['priority']=='primary' for x in aligned):,} 条上游为 primary。

## 存活与切换

[§4.4 校验]({base}/07_reference.csv)以 64×64×256、K_b=32 的两个连续输出块验证切换。两 Bank 各 32 KiB，Ping、Pong 各放 4 KiB A、4 KiB B、16 KiB C，峰值各 24 KiB，总计 48 KiB，与 [01 手算]({base}/01_reference.csv)一致。第 8 段使用 A1/B1，第一块 C 仍写 C0。第 9 段 A/B 回到 0 号副本，上一块 C0 仍待搬出。不能按输入段号给 C 分配副本。开发中修正了地址表和存活表合并时重复传入 slot 的问题，保留对应回归测试。

本轮没有跨块保留输入的 06 候选。222 和 221 每次新输入分配轮换 A/B，111 复用同槽。方案 C 按子组内的 K 段轮换。双 C 按完整输出块轮换，单 C 在本块复用。方案 B 段间部分和沿用同一 C 槽。单 C 的搬出及下一次写入能否如期衔接仍待验证。

## 实际地址与集中访问反例

以下是 `s063056_c128_1RW_n4_w128_striped_offset`。基址以 SPM 零点计，行数为槽内逻辑行。A/B 同列首字用相同行号作配对探针。

| 槽 | 基址 B | 行数 | 步长 B | 大小 B | 首 Bank | Bank 行号 |
|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(addresses)}

- 基准步长 128 B = 8 字，8 mod 4 = 0。A0 的 128 个行首全部进入 Bank 0。B0 原本也从 Bank 0 开始。B 基址单独移动 16 B 后，配对行首同 Bank 次数从 128 降到 0。地址总跨度 98,320 B，最满 Bank 为 24,592 B。
- 只改行填充时，144 B = 9 字，9 mod 4 = 1。A0 行首按 0、1、2、3 轮转，每 Bank 32 个。A/B 各两份共 512 行，C 两份共 128 行，额外 640×16 = 10,240 B。总预留从 96 增至 106 KiB，每 Bank 26.5 KiB。A 和 B 同步轮转，配对仍有 128 次同 Bank。分散连续行与错开两个流是不同的目标。

## 同峰值组织对照

均为 s063056 的基准布局。末列前一列为最忙 Bank 的窗口字访问次数/周期。4×64 的 grouped 与 pingpong 对照体现了组内分布的重要性。

| Bank 数 × bit | 布局 | 最满 Bank KiB | 最小余量 KiB | 峰值 | 判定 |
|---|---|---:|---:|---:|---|
{chr(10).join(compare)}

**统计口径。** 容量按整层检查。请求沿用 05 的三个连续块（222）或周期性单块（111、221），未展开到逐拍。逐动作统计各 Bank 的字访问次数，除以该动作的预算，在所有起止边界上叠加。1RW 取读写和，1R1W 取两方向较大值。大于 1 记 pressure。同时段同 Bank 共享端口的动作对仅表示潜在竞争，行首配对也没有假定同拍就绪。启动、排空、真实访问次序、响应延迟、仲裁和排队仍会改变结果。

## 复现、限制与交接

工作目录为 `analysis/roofline/`。入口自动执行测试，已有结果可单独运行末行复核。

```bash
{run.record['command']}
{test['command']}
ROOFLINE_RUN_ID={run.id} python3 -m pytest -q tests/test_step07.py
```

[校验输出]({base}/07_tests.txt)为 `{test['summary']}`。测试核对整层区间、同槽复用、各 Bank 整数字边界、地址重叠、逐 Bank 峰值、填充、跨字拆分、读写总字节守恒与反例。[生效配置]({base}/07_config.yaml)和[运行记录]({base}/07_manifest.json)保存输入、命令及产物摘要。

第 08 步可通过[布局表]({base}/07_layout.csv)、[逐 Bank 用量]({base}/07_bank_usage.csv)、[槽地址]({base}/07_slots.csv)、[整层区间]({base}/07_lifetimes.csv)、[窗口事件]({base}/07_events.csv)及[行首探针]({base}/07_stride.csv)复现结果。字段和关联规则见[数据字典](../../README.md#第-07-步数据字典)。应保留 static_fit 与 pressure 对照，排除 overflow。还需第 04 步依赖与访存规则、请求源并发限制、读延迟和写入可见性假设。本步指定实验已运行，未执行第 08–10 步或 RTL 仿真。
"""
    (run.reports / "07_Bank映射与容量复核.md").write_text(doc, encoding="utf-8")
