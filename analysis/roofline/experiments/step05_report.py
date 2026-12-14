"""Render the step 05 evidence directly from the persisted tables."""
import csv
from collections import Counter
from experiments.common import read_csv


def heatmap(path, cfg):
    """Each cell is one scan row, including illegal A shapes and capacity failures."""
    cells = {}
    with (path / "05_scan.csv").open() as f:
        for r in csv.DictReader(f):
            if (
                r["D"],
                r["P_K"],
                r["utilization_pct"],
                r["TE"],
                r["K_b"],
                r["dma_eff"],
                r["copies"],
            ) == ("8", "2", "80", "32", "64", "8", "222"):
                cells[r["strategy"], r["keep"], int(r["M_b"]), int(r["N_b"])] = r
    assert len(cells) == 64
    svg = [
        """<svg xmlns="http://www.w3.org/2000/svg" width="1140" height="932" viewBox="0 0 1140 932">
<title>FP16 tiling and aggregate DMA demand at 80% peak</title>
<defs><pattern id="h" width="8" height="8" patternUnits="userSpaceOnUse"><path stroke="#d7dfe5" d="M-2 2L2 -2M0 8L8 0M6 10L10 6"/></pattern></defs>
<rect width="100%" height="100%" fill="#f7f9fc"/>
<g font-family="DejaVu Sans, sans-serif" fill="#17364a">"""
    ]

    def text(x, y, value, size=15, fill="#17364a", bold=False, anchor="start"):
        svg.append(
            f'<text x="{x}" y="{y}" fill="{fill}" font-size="{size}" font-weight="{700 if bold else 400}" text-anchor="{anchor}">{value}</text>'
        )

    text(42, 46, "DMA demand by output block", 29, bold=True)
    text(
        42,
        78,
        "FP16 → FP32   /   1024³   /   D = 8   /   P_K = 2   /   80% target   /   TE = 32   /   K_b = 64",
        17,
    )
    text(
        42,
        106,
        "Full double buffering   /   512 KiB SPM   /   8 B/cycle DMA   /   Ara load and store ≤ 16 B/cycle each",
        16,
    )
    for i, (label, color) in enumerate(
        [("≤ 4", "#125e64"), ("4 – 6", "#28847f"), ("6 – 8", "#a2d9cd"), ("Rejected", "url(#h)")]
    ):
        x = 42 + i * 139
        svg.append(
            f'<rect x="{x}" y="130" width="30" height="18" rx="3" fill="{color}" stroke="#b1c5ce"/>'
        )
        text(x + 40, 145, label, 14)
    text(630, 145, "Cell = DMA B/cycle    ·    Rows M_b ↓    ·    Columns N_b →", 15, bold=True)
    labels = [
        "A    Resident output",
        "B    Spill between K segments",
        "C    Reload inputs per group",
        "C    Retain complete A/B panels",
    ]
    for i, (st, keep) in enumerate(cfg["strategies"]):
        x, y = 42 + i % 2 * 555, 195 + i // 2 * 341
        text(x, y, labels[i], 19, bold=True)
        for j, v in enumerate(cfg["N_b"]):
            text(x + 113 + j * 111, y + 32, v, 14, bold=True, anchor="middle")
        for j, m in enumerate(cfg["M_b"]):
            text(x + 42, y + 76 + 63 * j, m, 14, bold=True, anchor="end")
            for l, n in enumerate(cfg["N_b"]):
                r = cells[st, keep, m, n]
                X, Y = x + 59 + l * 111, y + 41 + 63 * j
                fail = r["pass_512"] == "0"
                reason = " + ".join(
                    {"capacity": "S", "residency": "T", "ara_load": "L", "dma": "D"}[s]
                    for s in r["reason"].split("|")
                    if s
                )
                v = float(r["dma_B_per_cycle"] or 0)
                color = (
                    "url(#h)"
                    if fail
                    else "#125e64"
                    if v <= 4
                    else "#28847f"
                    if v <= 6
                    else "#a2d9cd"
                )
                svg.append(
                    f'<g><title>{r["case_id"]}  M_b={m} N_b={n}  {r["reason"] or "average pass"}</title><rect x="{X}" y="{Y}" width="106" height="58" fill="{color}" rx="5"/></g>'
                )
                text(
                    X + 53,
                    Y + (26 if fail else 35),
                    f"{v:g}" if v else "—",
                    18,
                    "#17364a" if fail or v > 6 else "white",
                    True,
                    "middle",
                )
                if fail:
                    text(X + 53, Y + 46, reason, 13, "#9a3926", True, "middle")
    text(
        42,
        880,
        "Rejected cells     T  exceeds four resident tiles      S  over capacity      D  DMA over budget      L  Ara load over budget",
        15,
        bold=True,
    )
    text(
        42,
        909,
        "Average necessary conditions only. Hover a cell for its scan ID. A dash indicates no legal resident mapping.",
        14,
    )
    return "\n".join(svg + ["</g></svg>"])


def tables(rows, cfg):
    idx = {
        (
            int(r["D"]),
            int(r["P_K"]),
            int(r["utilization_pct"]),
            r["subset"],
            r["kind"],
            int(r["fixed"]),
        ): r
        for r in rows
    }
    out = []
    for u in cfg["utilization_pct"]:
        for group, label in (("any", "全部缓冲策略"), ("222", "全双缓冲")):
            out.extend(
                [
                    f"### {u}% 目标 · {label}",
                    "",
                    "| D | P_K | 8 | 12 | 16 | 32 | 64 KiB | 128 KiB | 256 KiB | 512 KiB |",
                    "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for d in cfg["D"]:
                for pk in cfg["P_K"]:
                    values = []
                    for kind, xs, k in (
                        ("min_capacity", cfg["dma_B_per_cycle"], "spm_KiB"),
                        ("min_dma", cfg["capacity_KiB"], "dma_B_per_cycle"),
                    ):
                        for x in xs:
                            r = idx[d, pk, u, group, kind, x]
                            values.append(
                                ("—" if not r[k] else f"{float(r[k]):g}")
                                + ("†" if r["status"] == "outside_grid" else "")
                            )
                    out.append(f"| {d} | {pk} | " + " | ".join(values) + " |")
            out.append("")
    return "\n".join(out)


def render(run, cfg, stats, passed):
    folder = run.results
    choices = read_csv(folder / "05_shortlist.csv")
    frontier = read_csv(folder / "05_bounds.csv")
    reg = read_csv(folder / "05_regression.csv")
    counts = stats["counts"]
    failures = Counter()
    for reason, count in counts.items():
        if not reason.startswith("pass"):
            for key in reason.split("|"):
                failures[key] += count
    desc = {
        "residency": "A 超过四块矩阵 tile",
        "shape": "指令形状",
        "ara_load": "Ara 装载",
        "ara_store": "Ara 存储",
        "vrf_rw": "VRF 合计",
        "dma": "DMA 合计",
        "spm_total": "SPM 乐观上限",
        "capacity": "超过 512 KiB",
    }
    causes = "、".join(f"{desc[k]} {n:,}" for k, n in failures.most_common())
    targets = Counter(x["status"] for x in frontier)
    controls = []
    for r in choices:
        if r["kind"] != "K_control":
            continue
        controls.append(
            "| "
            + " | ".join(
                [
                    r["case_id"],
                    r["K_b"],
                    str(int(r["spm_reserved_B"]) // 1024),
                    *[
                        f"{float(r[k]):.4g}"
                        for k in (
                            "max_dma_B_per_cycle",
                            "max_read_B_per_cycle",
                            "max_write_B_per_cycle",
                            "max_total_B_per_cycle",
                            "max_ara_rw_B_per_cycle",
                        )
                    ],
                ]
            )
            + " |"
        )
    fig = run.figures / "05_tiling_heatmap.svg"
    fig.write_text(heatmap(folder, cfg), encoding="utf-8")
    base = f"../../results/{run.id}"
    test = run.record["tests"]
    doc = f"""# 第 05 步 · 分块与容量选择

**验收{'通过' if passed else '未通过'}** · `{run.id}` · FP16 → FP32，1024³，整层与完整输出块解析估算

## 对 VME 设计的直接影响

8×8、P_K=2、80% 目标下，DMA 固定 8 B/周期时，**全双缓冲的最低紧凑容量为 48 KiB**。采用方案 A、TE=32、64×64×32 分块（s058448），平均 DMA 为 6.8 B/周期，但第 04 步交接假设下峰值窗口达到 25.6 B/周期。保留这个容量临界点，同时保留 **96 KiB** 的 64×64×128 对照（s063056，落入 128 KiB 档）。后者保持相同平均流量，最大 DMA 窗口降至 6.827 B/周期，最大 SPM 聚合窗口为 19.2 B/周期。两点都需要实际布局和时序复核。

同一目标下，固定 64 KiB 容量时，全双缓冲最低 DMA 为 6.8 B/周期。固定 512 KiB 时可降到 2.8 B/周期（s128528，方案 B，TE=64，128×256×32，304 KiB）。代价是 Ara 平均装载 15.6、存储 12.8 B/周期。如果 Ara 读写串行共享 16 B/周期，这一方案将受限。TE 从 32 增至 64 还会将矩阵 tile 存储从 16 增至 64 KiB。

32×32 的两组阵列在本次范围内均无解。即使 TE=64、输入在一组中完全复用，A/B 最大可复用范围也只有 128×128。P_K=1、80% 时最低 Ara 装载为 25.6 B/周期，已经超过 16 B/周期。P_K=2 压力更高。单独增加 DMA 无法消除这个限制。

![固定分块扫描的 DMA 热力图](../../figures/{run.id}/{fig.name})

横轴 N_b，纵轴 M_b，格内为 DMA 需求（B/周期）。固定 8×8、P_K=2、80%、TE=32、K_b=64、全双缓冲、512 KiB 和 DMA 8 B/周期。斜线表示未通过平均筛选，T 为常驻 tile 超限，S 为容量超限，D 为 DMA 不足，L 为 Ara 装载不足。灰格无数值表示该常驻策略不成立。

## 输入与方法

按[分析计划](../../../../plan/GEMM_Roofline分析计划.md) §2.3、§4、§5.2 和 §7.3 第 05 步执行。输入包括同轮 [01 手算]({base}/01_reference.csv)、[02 阵列]({base}/02_array.csv)及[形状]({base}/02_shapes.csv)、[03 DMA]({base}/03_dma.csv)及[缓冲]({base}/03_buffers.csv)、[04 供数]({base}/04_traffic.csv)及[区间]({base}/04_intervals.csv)。核验运行状态与摘要。[配置快照]({base}/05_config.yaml) 记录扫描轴、前序 RTL 假设和布局。

1. 沿用 03 的 1024³ FP16、FP32 输出、C 初值零、MN 顺序和独立输出块。M_b、N_b 各取 32/64/128/256，K_b 取 32/64/128/256/完整 1024，TE 取 16/32/64，保留 TE 大于实际块、D 大于 TE 的情况。D 为 4/8/16/32，P_K 为 1/2，利用率为 80%/100%。本步规则整除，边界负载及跨精度实验留在计划指定步骤。
2. 方案 A 需 ceil(m/TE)×ceil(n/TE) ≤ 4，整块常驻，包括 1×4 和 4×1。方案 B 按 K 段遍历至多 2×2 的组，每段存 C，后续段恢复，只有最终 C 搬出。方案 C 按组完成 K，分别测试逐组重读和完整 A/B 面板保留。组内采用 04 的输入复用和指令内局部保留。FP16 的 LMUL=1、tk≤2，按实际行列组数检查寄存器，所需第五个基址取 v16。
3. 用 02 枚举指令形状，03 枚举搬移，04 生成四类事件。每个独立输出块覆盖完整 K，工作量 m×n×K。整层等于该块流量和工作量同时乘块数，因而两种范围的强度和平均需求相同。为容纳最多 64 个子组，时间网格每段取 max(8,4×组数) 份。整数细分保持半组预算。
4. SPM 采用 111、221、222 三种 A/B/C 副本数。按最大紧凑槽位乘副本数求和，使用 03 的分配与释放规则在三个连续块上另计逻辑峰值。容量筛选按预留总量进行。C 的中间值与终值共享缓冲。没有加入对齐、填充、FIFO、额外暂存。VRF、局部输入暂存和 16×TE² B 的矩阵存储单列。
5. 对每条路径使用 I=F/Q（MAC/B），P_target=u×D²×P_K，T=F/P_target，B_req=Q/T。P_roof 取指令形状上界和各已知 B_eff×I 的最小值，u_roof=P_roof/P_peak。同值瓶颈并列。DMA 按搬入加搬出，Ara 装载与存储分别按 16 B/周期，VRF 按 04 的 lane 字粒度读取加 A/B 写回、结构总上限 256 B/周期。SPM 仅用 §2.3 最大候选的理想满字合计 256 B/周期作乐观上界。阵列入口、未知持续带宽单列需求。未枚举 SRAM 组织。
6. 先比较未舍入的需求，再按容量档位判定。固定 DMA 时依次最小化预留容量、实际 DMA 需求。固定容量时依次最小化实际 DMA 需求、预留容量，并记录首个足够的 DMA 档。仍并列时先取较低 SPM 总需求、较小 TE、较小编号。反例与临界例包含仅超一项的点、容量等于档位的点、各带宽档最接近上限的通过点及固定策略对照。

## 两个方向的下限

各表前四列数值为固定 DMA 8/12/16/32 B/周期时所需的最小紧凑容量（KiB）。后四列为固定容量时所需的最低有效 DMA（B/周期）。**每格对应独立方案**，请按[边界表]({base}/05_bounds.csv)中的编号查询[候选表]({base}/05_shortlist.csv)。— 表示扫描范围内没有满足其他必要条件的点。† 表示需求超出硬件档位。允许单缓冲时的最低值仅代表平均流量和静态容量下限。A/B 双缓冲且 C 单缓冲的 221 结果也完整保存在边界表中。

{tables(frontier,cfg)}
## 交接窗口与反例

下表固定 8×8、P_K=2、80%、TE=32、方案 A、64×64 输出块、222，DMA 8 B/周期。带宽为各自最忙窗口的平均 B/周期。读写峰值可发生在不同时间，聚合列按同时段相加后再取最大值。

| 编号 | K_b | KiB | DMA | SPM 读 | SPM 写 | SPM 合计 | Ara 读写合计 |
|---|---:|---:|---:|---:|---:|---:|---:|
{chr(10).join(controls)}

全双缓冲复用 04 的预取、恢复、写回和搬出窗口，三个连续块覆盖首次、稳态交接和尾部排空。末块单独留一段排空。小 K_b 的峰值受最后半段搬出预算影响，允许延后排空时需要重新评估。方案 B 仅一组时按 04 的 1∶2∶1 留恢复、计算、写回时间。三个块用于找局部需求峰值，未把启动排空时间计入整层平均预算。

以 s058440、s058444、s058448 对照，64×64×32 的 111、221、222 预留依次为 24、32、48 KiB。单 C 场景额外采用保守的周期性预算示例。计算每段一份，恢复与存储各半个子组，最终搬出一份，搬完才复用 C。111 每次搬入另占一份，221 将搬入叠在前一段处理期间。将这些时段按比例归一到一个块的目标预算。111 可留给计算的占比仅 48.85%，不足以满足 80% 目标。221 约 95.52%，仍有访存窗口风险。该调度假设只用于标出风险，不改变平均筛选。未建模发射、反压、排队或逐拍授权。

固定同样阵列和目标，改用 128×128×64、TE=32、222。方案 B（s118544）需 192 KiB、DMA 3.6 B/周期，Ara 读写合计 18.8 B/周期。方案 C 逐组重读（s118736）需 160 KiB、DMA 6.8 B/周期，保留完整 A/B（s118928）可将 DMA 降至 3.6 B/周期，需 1152 KiB，超过容量范围。方案 A 需 16 个常驻 tile，直接淘汰。

## 覆盖和校验

- 4×4×5×3 分块与 TE 组合，4 种执行与保留策略，8 组阵列，2 档目标，3 种缓冲和 4 档 DMA，共 {stats['scan']:,} 行。每行对四档容量分别判断，共 {stats['capacity_checks']:,} 次。通过 64/128/256/512 KiB 平均必要条件的行数依次为 {' / '.join(format(counts['pass_'+str(x)],',') for x in cfg['capacity_KiB'])}。各档存在包含关系。
- 至少一档通过 {counts['pass']:,} 行，淘汰 {stats['scan']-counts['pass']:,} 行。按条件统计为{causes}。同一点可违反多项，常驻非法点停止计量。
- {len(frontier)} 项边界查询中，档内有解 {targets['analytical_only']} 项，超档 {targets['outside_grid']} 项，无解 {targets['no_solution']} 项。{len(choices)} 条选择记录共用 {len(set(r['case_id'] for r in choices))} 个算例的 {stats['windows']:,} 条[窗口记录]({base}/05_windows.csv)。
- [回归表]({base}/05_regression.csv)共 {len(reg)} 项，非零差异 {sum(float(x['delta'])!=0 for x in reg)} 项。复算第 01 步全部六个算例与第 03 步主场景全部 16 行，并核对 02 预算、04 平均和窗口峰值。独立测试还按闭式公式复核流量、容量、每行淘汰原因、最小值和窗口积分。[测试记录]({base}/05_tests.txt)为 `{test['summary']}`。

## 复现与交接

工作目录为 `analysis/roofline/`。前两行分别为实验入口和自动测试。已有结果时只运行最后一行进行只读复核。

```bash
{run.record['command']}
{test['command']}
ROOFLINE_RUN_ID={run.id} python3 -m pytest -q tests/test_step05.py
```

[运行记录]({base}/05_manifest.json)列出输入与产物摘要。通过 [05_scan.csv]({base}/05_scan.csv) 的 profile_id 查 [05_profiles.csv]({base}/05_profiles.csv) 的四类流量、强度及各通路上界。字段说明见[数据字典](../../README.md#第-05-步数据字典)。

**未验证项**包括输入复用、局部缓冲和发射能力、Ara 读写切换、DMA 持续服务及重叠、窗口分配、VRF 争用和存储可见性。所有通过项均仅为解析候选。本步规定实验已运行。未执行第 06–10 步或 RTL 实测。

**第 06 步输入**为同轮候选参数、容量档与预留峰值、同时间轴读写量及聚合需求、代表性反例、配置及计划 §2.3 的 SRAM 候选参数。实际可用容量、单 Bank 服务能力、地址布局和时序仍需后续验证。
"""
    (run.reports / "05_分块与容量选择.md").write_text(doc, encoding="utf-8")
