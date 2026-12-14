"""Step 06 report and comparisons from persisted screening decisions."""
from collections import Counter, defaultdict
from experiments.common import read_csv


def series(rows):
    result = defaultdict(list)
    for r in rows:
        result[r["organization"]].append(r)
    return result


def count(rows, key):
    return sum(r[key] == "True" for r in rows)


def plot(groups, path):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(13, 5.5), facecolor="#ffffff")
    a, b = fig.subplots(1, 2)
    fig.subplots_adjust(left=0.129, bottom=0.185, right=0.971, top=0.74, wspace=0.28)
    ink = "#16384b"
    teal = "#087871"
    navy = "#265a89"
    orange = "#ba512b"
    fig.text(
        0.025,
        0.92,
        "SPM service bounds   /   FP16 GEMM   /   1024³",
        fontsize=18,
        color=ink,
        weight="bold",
    )
    fig.text(
        0.025,
        0.856,
        "Ideal word packing and balanced service across banks     •     Equal total memory within each comparison",
        color="#486575",
        fontsize=11,
    )
    for ax, title in [
        (a, "128-bit words     /     335 case–capacity pairs"),
        (b, "Window margin     /     D = 8, P_K = 2, 80%"),
    ]:
        ax.set_title(title, color=ink, loc="left", weight="bold", fontsize=12, pad=13)
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, colors=ink, pad=7, labelsize=10)
        ax.set_axisbelow(True)
        ax.grid(axis="x" if ax == a else "y", color="#e2eaed")
    keys = ["1RW_n1_w128", "1R1W_n1_w128", "1RW_n2_w128", "1RW_n4_w128", "1RW_n8_w128"]
    a.set_yticks(range(5), ["1 × 1RW", "1 × 1R1W", "2 × 1RW", "4 × 1RW", "8 × 1RW"])
    for field, label, color, shift in [
        ("avg_pass", "Mean", navy, -0.17),
        ("window_pass", "All windows", teal, 0.17),
    ]:
        bars = a.barh(
            [i + shift for i in range(5)],
            [count(groups[k], field) for k in keys],
            height=0.29,
            color=color,
            label=label,
        )
        a.bar_label(bars, padding=5, color=ink, fontsize=9)
    a.invert_yaxis()
    a.set_xlim(0, 380)
    a.legend(frameon=False, ncol=2, loc="upper center", bbox_to_anchor=(0.45, -0.12))
    b.axhspan(-24, 0, color="#fff2e8")
    b.axhline(0, color="#627884", lw=1)
    for key, label, color, marker in [
        (keys[2], "2 × 128 = 4 × 64   (1RW)", teal, "o"),
        (keys[1], "1 × 128   (1R1W)", navy, "s"),
        (keys[0], "1 × 128   (1RW)", orange, "^"),
    ]:
        lookup = {r["step05_case_id"]: float(r["window_margin_B_per_cycle"]) for r in groups[key]}
        ys = [lookup[c] for c in ("s058448", "s060752", "s063056", "s065360")]
        b.plot(range(4), ys, marker=marker, ms=7, lw=2.2, color=color, label=label)
        if marker == "o":
            for i, y in enumerate(ys):
                b.text(i, y + 1.65, f"{y:+g}", color=color, ha="center", fontsize=10, weight="bold")
    b.set_ylabel("B/cycle", color=ink)
    b.set_xticks(range(4), ["32", "64", "128", "256"])
    b.set_xlim(-0.23, 3.23)
    b.set_ylim(-25, 22)
    b.set_xlabel("K block depth     /     64 × 64 output, TE = 32", color=ink, labelpad=8)
    b.legend(frameon=False, fontsize=8, loc="lower right")
    fig.savefig(path, dpi=150)


def render(run, cfg, passed):
    rows = read_csv(run.results / "06_sram.csv")
    groups = series(rows)
    selected = read_csv(run.results / "06_candidates.csv")
    windows = read_csv(run.results / "06_windows.csv")
    plot(groups, run.figures / "06_sram.png")
    table = []
    for group in groups.values():
        r = group[0]
        table.append(
            f"| {r['word_bits']} | {r['banks']} | {r['port']} | {r['peak_B_per_cycle']} | "
            f"{count(group,'avg_pass')} | {count(group,'window_pass')} | {count(group,'eligible')} |"
        )
    compare = []
    for key in (
        "1RW_n1_w128",
        "1R1W_n1_w128",
        "1RW_n2_w128",
        "1RW_n4_w128",
        "1RW_n8_w128",
        "1RW_n4_w64",
    ):
        r = next(x for x in groups[key] if x["step05_case_id"] == "s063056")
        compare.append(
            f"| {r['banks']} × {r['word_bits']} bit {r['port']} | {int(r['bank_B'])//1024} | "
            f"{r['depth_words']} | {r['avg_margin_B_per_cycle']} | {r['window_margin_B_per_cycle']} | "
            f"{r['worst_interval_id']} | {r['worst_service_cycles_lb']} / {float(r['worst_budget_cycles']):g} |"
        )
    stats = Counter(r["priority"] for r in selected)
    folder = f"../../results/{run.id}"
    test = run.record["tests"]
    doc = f"""# 第 06 步 · SRAM 组织初筛

**验收{'通过' if passed else '未通过'}** · `{run.id}` · 解析估算 · 单 Tile FP16 → FP32，1024³

## 优先交接的组织

对第 05 步的 **s063056**，建议在相同的 **128 KiB** 总容量下优先复核 **2 Bank × 128 bit × 1RW** 和 **4 Bank × 64 bit × 1RW**。两者的满字合计上限均为 32 B/周期。平均需求 13.6，余量 18.4。最忙窗口需求 19.2，余量 12.8。两者的总量检查相同，实际差异取决于各 Bank 负载及未满字访问。

该点固定 D=8、P_K=2、80% 目标、DMA 8 B/周期、TE=32、64×64×128 分块、方案 A 和全双缓冲。预留 96 KiB，紧凑余量 32 KiB。两种组织的理论最少 Bank 数按平均值分别为 1、2，按窗口分别升至 2、3。64 bit 的三 Bank 下限在候选档内向上取四个 Bank。

![端口通过数和窗口余量](../../figures/{run.id}/06_sram.png)

左图统计 335 组输入各自在 128 bit 下的端口判定，未剔除第 05 步反例。右图固定上述算例的输出块、阵列、目标和缓冲，改变 K_b，采用第 05 步对应容量档 64、64、128、256 KiB。负值表示相应端口预算不足。1R1W 的余量按较紧的一侧计算。

## 输入与范围

依据[分析计划](../../../../plan/GEMM_Roofline分析计划.md) §2.3、§6.1、§7.2 和 §7.3 第 06 步。读取第 05 步的[配置]({folder}/05_config.yaml)、[候选]({folder}/05_shortlist.csv)、[整层与输出块]({folder}/05_profiles.csv)、[窗口]({folder}/05_windows.csv)，核验[运行清单]({folder}/05_manifest.json)的轮次、通过状态及文件摘要。

- 402 条选择记录，按上一步编号与容量合并为 335 组。同一编号在不同容量下分别判断。323 个不同编号均有完整窗口，共 86,642 条，无需重新生成。保留上步淘汰点作反例。
- 沿用每条候选指定的 64、128、256 或 512 KiB 档。各档只在同一容量内比较组织。先固定 128 bit，再比较 64 和 256 bit。每种字长取 1、2、4、8 个 1RW 和一个 1R1W 对照。共 60 种容量与组织的组合。
- [本步配置]({folder}/06_config.yaml)假定每个 Bank 等容，读延迟一拍，支持字节写使能，按整字分配，允许满字打包及理想均衡。单拍发出后何时能消费数据、1R1W 同址语义、字节写支持及连续接收能力均待硬件验证。

## 计算与判定

总容量 S 按 1 KiB = 1024 B 换算。字长 W_bit 对应 w=W_bit/8 B，单 Bank 容量 S/N，深度 S/(Nw) 个字，两者要求整数。紧凑容量按第 05 步预留量检查。当前没有逐 Bank 占用数据。

| 判定 | N 个 1RW | 单个 1R1W |
|---|---|---|
| 理论端口限制 | 每 Bank 同拍最多一次读或写 | 同拍至多一读和一写 |
| 满字峰值，B/周期 | 共用 Nw | 单向 w，同时读写合计最多 2w |
| 平均或窗口余量 | Nw − (B_R + B_W) | min(w − B_R, w − B_W) |
| 理论最少 Bank 数 | ceil((B_R + B_W)/w) | ceil(max(B_R,B_W)/w)，大于 1 时该单 Bank 对照不满足 |
| 发出全部字访问的周期下界 | ceil((R + W)/N) | max(R, W) |

表中 R 和 W 分别为读、写字次数下界，按各方向字节数除以 w 向上取整。先检查整层和完整输出块，再逐个检查原始窗口。窗口时长取 tick 数乘第 05 步每 tick 周期数，读写量按该时段各自的均摊速率积分。同一窗口内先合计再取峰值。窗口预算可以是分数，按输入的整数 tick 比例重建有理数。各窗口的字次数是单独兑现该预算时的估算，不跨窗口相加。服务下界只计请求发出，未把读延迟重复计入端口占用。

第 05 步的全双缓冲轨迹包括三个连续块，另两种副本取一个周期性块。窗口是解析时间分配，超限表示该分配有压力，换调度或允许排队时结论可能改变。读写与活跃动作、时长完全相同的区间在同一算例内合并，保留原始区间号。输入的单拍请求上界单列，未直接作为持续需求。

## 全部组织的结果

每行同一组 335 个输入。平均列只检查平均端口，窗口列同时检查窗口速率和发出字访问的周期下界。综合列还要求第 05 步通过、预留容量不超档和平均检查通过。峰值单位为 B/周期。

| 字长 bit | Bank 数 | 端口 | 合计峰值 | 平均通过 | 全部窗口通过 | 综合通过 |
|---:|---:|---|---:|---:|---:|---:|
{chr(10).join(table)}

共 {len(rows):,} 行[组织结果]({folder}/06_sram.csv)，{count(rows,'eligible'):,} 行通过综合必要条件。另有 {sum(r['reason']=='window' for r in rows):,} 行只在窗口上超限。存有 {len(windows):,} 条[分组窗口记录]({folder}/06_windows.csv)，覆盖全部原始窗口与 15 种组织。窗口的独立整数周期判定和速率判定有 {sum(r['service_pass']!=r['rate_pass'] for r in windows)} 处不一致。

**同峰值比较。** 2×128 与 4×64 的 1RW 组合在全部 335 组输入上的窗口判定一致。单个 128 bit 1R1W 也有 32 B/周期的合计峰值，但在其中 59 组上，2×128 的 1RW 满足窗口而该对照超限。例如 s060752 的聚合峰值为 25.6，写峰值为 19.2，超过 1R1W 写侧 16 的上限。该点还带有上游 DMA 窗口风险。

## 代表点的带宽与容量余量

以下为 s063056，单 Bank 容量以 KiB 计，余量以 B/周期计。每行选取该组织端口余量最小的窗口，末列为服务周期下界与窗口预算。1R1W 选择较紧的方向。

| 组织 | 单 Bank | 深度（字） | 平均余量 | 窗口余量 | 原窗口号 | 周期下界 / 预算 |
|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(compare)}

以窗口 9 为例，读 6.4、写 12.8 B/周期，2,560 周期共读 16 KiB、写 32 KiB。2×128 需发出 1,024 个读字和 2,048 个写字，均衡下至少 1,536 周期。4×64 需发出两倍字数，Bank 数也加倍。同一方案的单 Bank 128 bit 1RW 虽有 2.4 B/周期平均余量，窗口仍差 3.2 B/周期。读写峰值出现在不同窗口时，不能把两者相加作为聚合峰值。

**局部写。** [单请求对照]({folder}/06_access.csv)按字内偏移计算触及字数，首尾未满字各占一次访问。128 bit 下偏移 4 B 写 16 B 涉及两个不完整字，支持字节写时需要两次写。若无字节写使能并需保留未覆盖字节，增加两次读，单端口至少四拍。256 bit SRAM 上一次独立的 16 B 写也未满字。输入窗口只有有效载荷，缺少实际请求拆分与合并信息，应用扫描使用理想打包下限，没有臆造读改写次数。

## 交接和验证

[交接候选]({folder}/06_candidates.csv)共 {len(selected):,} 行。每个输入和字长保留满足条件的最少多 Bank 1RW 档，另保留合格的单 Bank 对照、同峰值对照和 K_b 对照的 128 bit 组织。优先检查 {stats['primary']:,} 行，其余 {stats['review']:,} 行有上游 DMA、Ara 或计算窗口风险，留作有条件的对照。串行 Ara 读写风险作为单列假设。未通过的组织及失败原因仍保存在全表。详见[字段说明](../../README.md#第-06-步数据字典)。

在 `analysis/roofline/` 运行。前两行为入口和入口调用的测试。已有同轮产物时仅用最后一行复核，避免覆盖。

```bash
{run.record['command']}
{test['command']}
ROOFLINE_RUN_ID={run.id} python3 -m pytest -q tests/test_step06.py
```

[测试输出]({folder}/06_tests.txt)为 `{test['summary']}`。检查总容量、整数深度、字节单位、单端口互斥、双端口方向、局部写、逐窗口覆盖、前序标记及四份 CSV 复算。[清单]({folder}/06_manifest.json)保存命令及输入与产物 SHA-256。

**第 07 步所需输入**为本步候选表及窗口结果、第 03 步副本分配与释放规则、第 05 步的分块、组序和保留策略。后续仍需确认实际地址、布局填充、逐 Bank 容量及冲突。通过必要条件不保证无冲突或按期完成。第 06 步指定实验已完成，未进行第 07–10 步或 RTL 仿真。
"""
    (run.reports / "06_SRAM组织初筛.md").write_text(doc, encoding="utf-8")
