"""Publish step 15 evidence and the three views of the same complete case IDs."""
from collections import Counter
import csv
from experiments.common import write_csv
from experiments.plots import tradeoffs

TIERS = ("B", "M1", "M2", "M3", "M4", "H1", "H2")
SCENES = dict(square="方阵", short="短 K", rectangle="矩形", edge="非整除", decode="M=1")


def block(r):
    return f"{r['M_b']}×{r['N_b']}×{r['K_b']} / {r['TE']}"


def choose(rows):
    pool = [r for r in rows if r["status"] == "时序达标"]
    if not pool:
        return next(r for r in rows if r["tier"] == "B")
    return max(
        pool, key=lambda r: (r["mac_per_cycle"], -r["capacity_KiB"], -r["cpu_p99"], -r["banks"])
    )


def coverage(run, cfg, rows, history):
    data = []

    def put(step, cid, status, reason="", gap="", scene="", tier="", source=""):
        data.append(
            dict(
                run_id=run.id,
                step=step,
                case_id=cid,
                status=status,
                reason=reason,
                gap_pp=gap,
                scene=scene,
                tier=tier,
                source=source,
            )
        )

    s11, s12, s13, s14 = history
    for r in s11.values():
        put(
            11,
            r["case_id"],
            "解析可行" if r["pass_bound80"] == "True" else "未达标",
            r["limit"],
            source="11_bandwidth.csv",
        )
    for r in s12.values():
        put(
            12,
            r["case_id"],
            "解析可行" if not r["reason"] else "未达标",
            r["reason"],
            source="12_shortlist.csv",
        )
    for r in s13.values():
        sim = r["status"] == "simulated"
        put(
            13,
            r["case_id"],
            ("时序达标" if r["target_met"] == "True" else "未达标") if sim else "未覆盖",
            "SPM only" if sim else r["status"],
            source="13_timing.csv",
        )
    for r in s14.values():
        if r["scenario"] == "gemm":
            put(
                14,
                r["case_id"],
                "时序达标" if float(r["utilization"]) >= 0.8 else "未达标",
                r["max_channel"],
                source="14_topologies.csv",
            )
    for r in rows:
        put(
            15,
            r["case_id"],
            r["status"],
            r["bottleneck"] if r["gap_pp"] else "",
            r["gap_pp"],
            r["scene"],
            r["tier"],
            "15_summary.csv",
        )
    for tier in TIERS:
        for name in SCENES:
            for i, (m, n, k, te) in enumerate(cfg["blocks"]):
                gap = 2 * ((m + n) * k * 2 + m * n * 4) / 1024 - cfg["tiers"][tier][3]
                if gap > 0:
                    put(
                        15,
                        f"{tier}_{name}_{i}_FP16",
                        "未达标",
                        f"capacity +{gap:g} KiB",
                        "",
                        name,
                        tier,
                        "selection.yaml",
                    )
    write_csv(run.results / "15_coverage.csv", data)
    return len(data)


def publish(run, cfg, rows, history):
    fixed = {r["tier"]: r for r in rows if r["scene"] == "square" and r["group"] == "fixed"}
    winners = {(r["tier"], r["scene"]): r for r in rows if r["best"]}
    best = {t: winners[t, "square"] for t in TIERS}
    primary = choose(list(best.values()))
    mid = choose([best[t] for t in TIERS if t.startswith("M")] + [best["B"]])
    baseline = best["B"]
    ref, fail = [next(x for x in rows if x["step14_id"] == id_) for id_ in ("x016", "x023")]
    alt = choose([r for r in [baseline, mid, ref] if r is not primary])
    for r in rows:
        r["recommendation"] = "主选" if r is primary else "备选" if r is alt else ""
        if r["group"] in ("fixed", "search"):
            base = (
                winners["B", r["scene"]]
                if r["best"]
                else next(
                    x
                    for x in rows
                    if x["scene"] == r["scene"] and x["tier"] == "B" and x["group"] == "fixed"
                )
            )
            r["comparison_id"] = base["case_id"]
            r["speedup_vs_B"] = r["mac_per_cycle"] / base["mac_per_cycle"]
            r["cpu_p99_delta"] = r["cpu_p99"] - base["cpu_p99"]
    with (run.results / "15_summary.csv").open("x", newline="") as f:
        fields = dict.fromkeys(
            "run_id case_id parent_case_id tier scene group best recommendation status hard_deadlines".split()
            + [k for r in rows for k in r]
        )
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    cov = coverage(run, cfg, rows, history)
    tradeoffs(run.figures / "15_tradeoffs.svg", TIERS, fixed, best)
    full = sum(r["status"] == "时序达标" for r in rows)
    hard = sum(r["hard_deadlines"] and r["status"] == "时序达标" for r in rows)
    rid = run.id
    data = f"../../results/{rid}"

    def summary(r):
        return f"{r['tier']}（{r['case_id']}），{r['D']}×{r['D']}、P_K={r['P_K']}、{r['topology']}、DMA {r['dma']} bit、{r['capacity_KiB']} KiB、{r['banks']}×128 bit 1RW，分块 / TE 为 {block(r)}。整层 {r['mac_per_cycle']:.2f} MAC/周期，利用率 {r['utilization']:.2%}，CVA6 P99 为 {r['cpu_p99']} 周期，超期 {r['deadline_misses']} 段"

    def gain(r, b):
        return f"{r['mac_per_cycle']/b['mac_per_cycle']:.3f}×，P99 {r['cpu_p99']-b['cpu_p99']:+d} 周期"

    def comparison(which):
        lines = [
            "|档|编号|分块 / TE|MAC/周期|利用率|对 B 吞吐倍数|P99 变化|超期段|距 80% 差 pp|",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for t, r in which.items():
            b = which["B"]
            lines.append(
                f"|{t}|{r['case_id']}|{block(r)}|{r['mac_per_cycle']:.2f}|{r['utilization']:.2%}|{r['mac_per_cycle']/b['mac_per_cycle']:.3f}|{r['cpu_p99']-b['cpu_p99']:+d}|{r['deadline_misses']}|{r['gap_pp']:.2f}|"
            )
        return "\n".join(lines)

    lines = [
        f"""# 第 15 步 · P1 架构与参数选型

**方阵主选**　{summary(primary)}。相对独立选块后的 B，{gain(primary,baseline)}。

**备选**　{summary(alt)}。保留 [08 原始基线](../../results/{cfg['base_run_id']}/08_timing.csv) 供联调。推荐条件为 FP16 1024³ 整层至少 80%，按模拟吞吐优先，完全同速时先取较小容量。没有 CVA6 延迟预算和宏成本，以上为模型候选。若每段均为硬期限，超期点不得验收。

## 同参数再选块

固定 FP16→FP32、VLSU 128 bit、DDR 256 bit、RR、Burst 上限 16、读写各 4 笔、DDR 首拍等待 50 周期、CPU 背景 25%。B 为 8×8/2，M1–M4 为 16×16/1，H1–H2 为 16×16/2。所有档按字交织，B 的 B 区偏移 16 B，其余零偏移。策略 A、222。比较表中 B 指同表的 8×8 对照，延迟单位周期。

### 固定 64×64×128，TE32

{comparison(fixed)}

### 各档在候选分块内独立优化

{comparison(best)}

![吞吐、利用率、CPU 延迟和存储](../../figures/{rid}/15_tradeoffs.svg)

## §8.1 阵列与带宽

以下三表均为独立选块后的方阵结果，按相同 run_id 和 case_id 读取[完整结果]({data}/15_summary.csv)。带宽为 B/周期，吞吐为 MAC/周期，容量为 KiB。方阵的 P_shape 等于峰值，M/N 与 K 利用率为 1。块内输入复用、VRF 局部保留、C 从零开始，块间重载。

|编号|D / P_K|峰值|分块 / TE|DMA 与 VLSU 各需|SPM 占用 / 档|矩阵 tile|入口峰值 / VRF 读需求|利用率上界 / 限制|
|---|---|---|---|---|---|---|---|---|"""
    ]
    for r in best.values():
        lines.append(
            f"|{r['case_id']}|{r['D']} / {r['P_K']}|{r['peak']}|{block(r)}|{r['dma_min']:g}|{r['spm_reserved_B']/1024:g} / {r['capacity_KiB']}|{r['matrix_tile_B']/1024:g}|{r['array_peak']} / {r['vrf_read_min']:g}|{r['u_roof']:.2%} / {r['limit'].replace('|','+')}|"
        )
    lines.append(
        """
### SRAM 明细

全部 1RW、零行填充。冲突率按等待端口的字请求计，增量为同一 AXI 模型下真实端口减无冲突端口的整层周期。持续值按实际完成时间计算。

|编号|总容量 / 单 Bank 高水位 B（总容量 KiB）|Bank × bit|B 偏移 B|读 / 写 / 合计需求|持续读 / 写|冲突率 / 增量周期|逐段按时|
|---|---|---|---|---|---|---|---|"""
    )
    for r in best.values():
        lines.append(
            f"|{r['case_id']}|{r['capacity_KiB']} / {r['high_water_B']}|{r['banks']}×128|{16 if r['tier']=='B' else 0}|{r['spm_read_req']:g} / {r['spm_write_req']:g} / {r['spm_total_req']:g}|{r['spm_read_rate']:.2f} / {r['spm_write_rate']:.2f}|{r['conflict_rate']:.2%} / {r['extra_cycles']}|{'是' if r['hard_deadlines'] else '否'}|"
        )
    lines.append(
        """
## §8.3 互联与交接

最忙通道按实际占用率统计，不能单凭占用判定因果。时序达标只针对整层 80%。

|编号 / 拓扑|DMA / DDR bit|持续 DMA / VLSU|吞吐 / 利用率|CPU P95 / P99|超期段 / 最大超期|最忙通道 / 证据|
|---|---|---|---|---|---|---|"""
    )
    for r in best.values():
        lines.append(
            f"|{r['case_id']} / {r['topology']}|{r['dma']} / {r['ddr']}|{r['dma_rate']:.2f} / {r['vlsu_rate']:.2f}|{r['mac_per_cycle']:.2f} / {r['utilization']:.2%}|{r['cpu_p95']} / {r['cpu_p99']}|{r['deadline_misses']} / {r['max_late']:g}|{r['max_channel']} / {r['status']}|"
        )
    x = history[3]
    control = next(r for r in rows if r["tier"] == "C2")
    lines.append(
        f"""
## 区分阵列、位宽、拓扑与分块收益

- 在 T2、DMA 256、4×128 bit、128 KiB 和共同分块下仅换阵列。对照 R 为 {ref['mac_per_cycle']:.2f} MAC/周期。M1 相对 R 为 {gain(fixed['M1'],ref)}。C2 即 16×16/2 相对 R 为 {gain(control,ref)}。
- [14 原始结果]({data}/14_topologies.csv) 的 x012、x016、x020 采用同一 8×8/2、4 Bank 和 256 bit DMA。T1、T2、T3 吞吐分别为 {', '.join(format(float(x[i]['mac_per_cycle']),'.2f') for i in ('x012','x016','x020'))}。同 T2、DDR 256 时，DMA 128/256/512 分别为 {', '.join(format(float(next(r['mac_per_cycle'] for r in x.values() if r['topology']=='T2' and r['axis'] in ('matched','dma') and int(r['dma'])==w)),'.2f') for w in [128,256,512])}。
- 主选硬件仅更改软件块及 TE，相对本档共同分块为 {gain(primary,fixed[primary['tier']])}。TE 同时改变矩阵存储容量，不把全部收益归因于 SPM。

## 边界与失败约束

表中为各档独立选块后的利用率，括号内是分块编号。各档固定分块和所有其他结果在 CSV 中。非整除单列 mn_idle、k_idle 记录空闲 MAC 槽，u_k 对有效 M/N 位置条件化。M=1 的 M 维上界为 1/D，单纯增加 DMA 仍不能用满阵列。

|场景|{"|".join(TIERS)}|
|---|{"---|"*len(TIERS)}"""
    )
    for scene, label in SCENES.items():
        cells = [
            f"{winners[t,scene]['utilization']:.2%} ({winners[t,scene]['block_index']})"
            for t in TIERS
        ]
        lines.append(f"|{label}|" + "|".join(cells) + "|")
    lines.append(
        """
### 未达标的 16×16 档

逐项给出独立优化后仍未达标的档。优先检查形状与串行 VLSU 的硬上限。其余按相对理想计算的额外周期分解，供数等待与其他阶段包含重叠影响。全部未达标点的 gap_pp、gap_MAC、vlsu_gap 和 vlsu_wait 另见 CSV。

|档 / 场景|利用率差 pp|吞吐差|首要约束或主要耗时|
|---|---|---|---|"""
    )
    for (t, s), r in winners.items():
        if t == "B" or not r["gap_pp"]:
            continue
        cause = (
            f"形状上界 {r['P_shape']:g} MAC/周期"
            if r["bottleneck"] == "shape"
            else f"VLSU 差 {r['vlsu_gap']:.2f} B/周期"
            if r["vlsu_gap"]
            else f"输入等待 {r['vlsu_wait']} 周期，其他开销 {r['phase_overhead']} 周期，最忙 {r['max_channel']}"
        )
        lines.append(f"|{t} / {SCENES[s]}|{r['gap_pp']:.2f}|{r['gap_MAC']:.2f}|{cause}|")
    lines.append(
        f"""
## 跟踪与交付

[11 档位]({data}/11_bandwidth.csv) → [12 候选]({data}/12_shortlist.csv) → [13 配对时序]({data}/13_timing.csv) → [14 事务时序]({data}/14_topologies.csv)。沿途分别改变分块、Bank 和实际链路配置，只在完整参数相同时复用结果。如下两条链均重跑并逐项核对整层周期、超期段、CPU P95/P99 和有效载荷。"""
    )
    for r in (ref, fail):
        lines.append(
            f"- {r['status']}　{r['step11_id']} → {r['step12_scan']} / {r['step12_id']} → {r['step13_id']} → {r['step14_id']} → {r['case_id']}，{r['cycles']} 周期，{r['utilization']:.2%}，差 {r['gap_pp']:.2f} pp。"
        )
    lines.append(
        f"""
主选从 R 的完整链路对照出发，使用 12 的 {primary['step12_scan']}，第 15 步按主选硬件重建地址、分块、DDR 与 SPM 事务。与 R 的整层吞吐及延迟对比为 {gain(primary,ref)}。第一轮 s063056 的逻辑占用 96 KiB，two_concurrent_banks 为 9,179,168 周期、4 段超期，当时未计 DDR 和 CPU。原 p1_review.csv 缺失，未将其作为证据。

### 规格书输入

- {summary(primary)}。CPU 64→128 bit 后与 128 bit VLSU 合并，系统口保留 DDR、SPM、外设及 DMA_CFG 控制访问。数据写方向按字节宽度标记，DMA 到 DDR 为 {primary['dma_DDR']}，DMA 到 SPM 为 {primary['dma_SPM']}，VLSU 到 SPM 为 {primary['vlsu_SPM']}，读方向反向。目标端分离读写，按拍 RR，DDR 控制器按突发授权。
- DMA 搬入搬出合计至少 {primary['dma_min']:g} B/周期，VLSU 串行装载 {primary['load_min']:g} 加存储 {primary['store_min']:g}。SPM 理想合计 {primary['banks']*16} B/周期，槽顺序 A、C、B，全双缓冲，C 初始为零，输入按 K×M、K×N 存放。DDR 物理 256 bit，控制器模型上限 32 B/周期。按上述五种负载验收，整层与硬期限分开签核。
- 仅为事务模拟。DDR 会话、控制器换向、字节写使能、SRAM 频率、VRF 仲裁、局部保留与转换器代价需 RTL 和宏数据。背景按相同压力、种子和理想计算段时长生成，跨阵列总请求数可不同。CPU 延迟是有限背景回放的估算，不能证明持续过载下的公平性。不推断面积、功耗或最高频率。

### 范围与校验

候选块依次为 {cfg['blocks']}，从 0 编号，最后一维为 TE。按相同硬件下整层吞吐选出每场景的 best。仅覆盖上述候选集。不同容量在地址完全相同且均通过 Bank 深度检查时共享时序。F=MNK，吞吐为 F/周期，利用率相对 D²P_K，最低带宽为字节量×目标吞吐/F。上界取形状、输入、VRF、SPM、DMA、VLSU 和 DDR 各上限的最小值。未对已模拟停顿重复乘效率。

[覆盖表]({data}/15_coverage.csv) 使用 step 区分来源，保留 11 全档、进入 13 的 12 候选、13 全部点与 14 整层对照。12 的其他解析可行点仍可在原始扫描表按 pass80_mask 和容量筛查。13 的仅解析点没有端口时序，标为未覆盖。第 15 步共 {len(rows)} 条时序结果，其中 {full} 条整层达标，{hard} 条同时逐段按时。另列出容量不够而未模拟的分块。INT8、BF16 在 B、M3、H1 用共同分块复核，FP32 仅在合法的 M3 复核。没有执行后续 RTL 校准。

[配置]({data}/15_config.yaml) · [校验]({data}/15_tests.txt) {run.record['tests']['summary']} · [命令与哈希]({data}/15_manifest.json)"""
    )
    (run.reports / "15_架构与参数选型.md").write_text("\n".join(lines) + "\n")
    return dict(
        rows=len(rows),
        coverage=cov,
        met80=full,
        hard=hard,
        primary=primary["case_id"],
        alternative=alt["case_id"],
    )
