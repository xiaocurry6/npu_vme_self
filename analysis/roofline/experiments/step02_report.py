"""Render the step 02 diagram and tables from the exported CSVs."""

from collections import Counter

from experiments.common import Run, read_csv


def plot(rows, path):
    from matplotlib.figure import Figure

    # All four precisions have the same ceiling at identical D and P_K when P_K <= KMAX.
    values = {
        (r["scenario"], r["precision"].split("->")[0], int(r["D"]), int(r["P_K"])): r
        for r in rows
        if r["utilization_pct"] == "80"
    }
    ds = (4, 8, 16, 32)
    colors = ["#136589", "#d36528", "#34816d"]
    fig = Figure(figsize=(11.6, 7.1), facecolor="white")
    (peak, thin), (edge, tail) = fig.subplots(2, 2)
    fig.subplots_adjust(left=0.09, right=0.96, bottom=0.1, top=0.83, hspace=0.66, wspace=0.27)
    fig.suptitle(
        "GEMM   /   Single-instruction compute limits",
        fontsize=17,
        weight="bold",
        color="#142f46",
        y=0.975,
    )
    fig.text(
        0.5,
        0.91,
        "Layer totals   ·   32 × 32 × 32 blocks   ·   TE = 32 unless labeled",
        fontsize=11,
        ha="center",
        color="#466277",
    )
    for ax, title in zip(
        (peak, thin, edge, tail),
        (
            "1024³   ·   peak reached for P_K ≤ KMAX",
            "M = 1   ·   active output positions",
            "D > TE or P_K > KMAX   ·   utilization ceiling",
            "K = 513   ·   idle K slots over the full layer",
        ),
    ):
        ax.set_title(title, color="#142f46", pad=12, weight="bold", fontsize=11)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#dce6eb")
        ax.spines[:].set_visible(False)
        ax.tick_params(which="both", length=0, labelsize=10, pad=6, colors="#284555")
    for pk, color in zip((1, 2, 4), colors):
        series = [float(values["main", "INT8", d, pk]["shape_mac_per_cycle"]) for d in ds]
        peak.plot(range(4), series, marker="o", lw=2, color=color, label=f"P_K={pk}")
    peak.set_yscale("log", base=2)
    peak.set_yticks([16, 64, 256, 1024, 4096], ["16", "64", "256", "1024", "4096"])
    peak.set_ylabel("MAC/cycle")
    peak.legend(
        frameon=False, ncol=3, loc="upper left", fontsize=9, handlelength=1, columnspacing=0.95
    )
    ticks = [f"D={d}" for d in ds]
    peak.set_xticks(range(4), ticks)

    def bars(ax, labels, series, palette, ylabel):
        rects = ax.bar(labels, series, color=palette, width=0.56)
        ax.set_ylabel(ylabel)
        ax.set_ylim(0, max(series) * 1.24)
        ax.bar_label(rects, labels=[f"{v:.4g}%" for v in series], padding=3, weight="bold")

    bars(
        thin,
        ticks,
        [100 * float(values["m1", "FP16", d, 2]["u_mn"]) for d in ds],
        colors[0],
        "M/N utilization (%)",
    )
    points = [
        ("d_gt_te", "FP16", 32, 2),
        ("pk_gt_kmax", "FP16", 8, 4),
        ("pk_gt_kmax", "FP32", 8, 2),
        ("pk_gt_kmax", "FP32", 8, 4),
    ]
    bars(
        edge,
        ["D / TE\n32 / 16", "P_K / KMAX\n4 / 2", "P_K / KMAX\n2 / 1", "P_K / KMAX\n4 / 1"],
        [100 * float(values[p]["utilization"]) for p in points],
        [colors[0], colors[2], colors[2], colors[2]],
        "Utilization (%)",
    )
    bars(
        tail,
        ["P_K=1", "P_K=2", "P_K=4"],
        [100 * (1 - float(values["k513", "INT8", 8, pk]["u_k"])) for pk in (1, 2, 4)],
        colors[1],
        "Idle share (%)",
    )
    fig.savefig(path, dpi=160)


def tables(rows):
    by_case = {(r["config_id"], r["utilization_pct"]): r for r in rows}
    main = [
        "| 精度 | D | P_K | 峰值 | 1024³ | M=1 | K=513 | TE=16 且 D=32 | 主场景预算 80% / 100%（周期） |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    extra = ["| 精度 | D | P_K / KMAX | 峰值 | 形状上界及可达性 | K 利用率 |", "|---|---:|---:|---:|---:|---:|"]

    def ceiling(key):
        if (key, "80") not in by_case:
            return "—"
        low, high = by_case[key, "80"], by_case[key, "100"]
        reach = (
            "双"
            if high["shape_reachable"] == "True"
            else ("80" if low["shape_reachable"] == "True" else "无")
        )
        value = f"{float(low['shape_mac_per_cycle']):.4f}".rstrip("0").rstrip(".")
        return f"{value}（{reach}）"

    for r in rows:
        if r["utilization_pct"] != "80":
            continue
        key = r["config_id"]
        name = r["precision"].split("->")[0]
        prefix = f"| {name} | {r['D']} | {r['P_K']}"
        if r["scenario"] == "main":
            limits = " | ".join(ceiling(key + s) for s in ("", "_m1", "_k513", "_d_gt_te"))
            budget = " / ".join(f"{int(by_case[key,p]['budget_cycles']):,}" for p in ("80", "100"))
            main.append(f"{prefix} | {r['peak_mac_per_cycle']} | {limits} | {budget} |")
        elif r["scenario"] == "pk_gt_kmax":
            extra.append(
                f"{prefix} / {r['KMAX']} | {r['peak_mac_per_cycle']} | {ceiling(key)} | "
                f"{float(r['u_k']):.0%} |"
            )
    return "\n".join(main), "\n".join(extra)


def render(run: Run, passed: bool):
    rows = read_csv(run.results / "02_array.csv")
    shapes = read_csv(run.results / "02_shapes.csv")
    reg = read_csv(run.results / "02_regression.csv")
    plot(rows, run.figures / "02_array.png")
    main, extra = tables(rows)
    counts = Counter(r["scenario"] for r in rows if r["utilization_pct"] == "80")
    limited = Counter(r["utilization_pct"] for r in rows if r["shape_limited"] == "True")
    record = run.record
    folder = f"../../results/{run.id}"
    tests = record["tests"]
    text = f"""# 第 02 步 · 阵列计算上界与形状损失

**验收{'通过' if passed else '失败，请核对测试与回归差异后再使用结果'}** · `{run.id}` · Python 解析估算

1024³ 主场景的 **{counts['main']} 个精度与阵列组合**都能在指令形状上达到峰值。最明显的损失出现在 M=1，阵列从 4×4 增至 32×32 时，利用率上界由 25% 降至 3.125%。K=513 的尾部损失小于 0.6%，仍会使部分组合无法达到 100% 目标。

![左上为主场景上界，右上为单行输出，左下为硬件并行度超过指令尺寸，右下为 K 尾部空闲比例](../../figures/{run.id}/02_array.png)

左上采用以 2 为底的对数纵轴，同一 D、P_K 下形状相同的曲线重合。右下纵轴表示空闲占比，其余百分比图表示利用率。左上和右下取包含全部三档 P_K 的 INT8，右上取 FP16、P_K=2。左下依次使用 FP16、FP16、FP32 和 FP32。

## 输入与实验边界

- 读取同轮 [01 配置]({folder}/01_config.yaml)、[01 回归数据]({folder}/01_reference.csv) 和 [01 运行记录]({folder}/01_manifest.json)。核对运行编号、通过状态及两份输入 SHA-256。依据 [计划](../../../../plan/GEMM_Roofline分析计划.md) §2.2、§3、§5.1、§5.2 和 [Zvt 笔记](../../../../note/Zvt矩阵扩展_spec阅读笔记.md) §2.3。
- [生效配置]({folder}/02_config.yaml) 沿用 VLEN=4096 bit、32 位矩阵视图、方案 A 和全双缓冲。以 32³ 分块固定比较，单块 32×32 输出在 TE=32 时占 1 块矩阵 tile，TE=16 时占 4 块。缓冲参数只作配置记录。
- 只统计整层的有效 MAC 与理想阵列周期。FP16、BF16 均累加到 FP32，KMAX=2。INT8 累加到 INT32，KMAX=4。FP32 累加到 FP32，KMAX=1。各精度独立评价，FP16 与 BF16 的槽位假设相同。所有扫描点 LMUL=1，每个输入操作数的 `tk×LMUL ≤ 8`。
- 主场景固定 1024³、TE=32，P_K 不超过 KMAX。单因素对照只改变 M、K、TE 或 P_K，后两组分别保持 D=32 或固定精度与 D。每个配置在峰值的 80%、100% 两档判定。只计算第 02 步，未运行第 03–10 步。

## 分块与计算

先沿每个轴切分 SPM 分块，再在块内按 TE、TE、KMAX 截取实际长度。各段 K 重新起算，末条指令不能借用下一段的元素。按相同 `(tm,tn,tk)` 合并并保存[形状与出现次数]({folder}/02_shapes.csv)，避免逐条展开大矩阵。

对每条指令，`F=tm×tn×tk`，`T=ceil(tm/D)×ceil(tn/D)×ceil(tk/P_K)`。峰值 `P_peak=D²×P_K`。整层以出现次数加权累加，`P_shape=ΣF/ΣT`。令 `S=ΣT×P_peak`，先将无效输出位置上的所有槽计入 `I_MN`，仅在有效输出位置计 K 空闲 `I_K`。因此

- `ΣF + I_MN + I_K = S`，`U_MN=(S−I_MN)/S`，`U_K=ΣF/(S−I_MN)`。
- `U_shape=U_MN×U_K=P_shape/P_peak`。先累加再取比值，避免尾指令与满指令等权。
- `P_target=u×P_peak`，`T_budget=ΣF/P_target`。仅当 `P_shape ≥ P_target` 才通过形状检查。受限项仍保留原预算。用整数和有理数作判定，表中吞吐最多显示四位小数。

## 单因素损失

| 对照 | 配置数 | 分析 |
|---|---:|---|
| M=1，N=K=1024 | {counts['m1']} | 每拍只有 1 行有效，U_MN=1/D，两档均受限。例如 FP16、D=8、P_K=2，峰值 128，上界为 16 MAC/周期。 |
| K=513，M=N=1024 | {counts['k513']} | P_K=1 满载。P_K=2、4 时 U_K 分别为 513/514 和 513/516，约 99.8054% 和 99.4186%。全部通过 80%，其中 16 项通过 100%。 |
| D=32，TE=16 | {counts['d_gt_te']} | 指令一次覆盖 16×16，只有阵列的 1/4 有效。即使四块输出均可驻留，同拍仍只发射一条指令。 |
| P_K > KMAX | {counts['pk_gt_kmax']} | 满长指令的 U_K=KMAX/P_K。FP16、BF16 上界为 50%，FP32 为 50% 或 25%。INT8 的三档 P_K 均未超限。 |

以 FP16、8×8、P_K=2 为例，K=513 时有 262,144 条 (32,32,2) 与 1,024 条 (32,32,1)。两类每条均需 16 周期。总计 537,919,488 MAC、4,210,688 周期。末条 K 只占一半槽位，整层损失约 0.195%。

## 各精度的主扫描及对照

峰值和各场景的计算上界单位均为 MAC/周期。括号内“**双**”表示通过两档目标，“**80**”表示仅通过 80%，“**无**”表示两档都受指令形状限制。“—”表示该 D 不满足 D>16，未安排此对照。主场景 100% 预算等于理想阵列周期。

{main}

### 单指令 K 长度不足的对照

{extra}

## 校验、复现与交接

- [整层数据]({folder}/02_array.csv) 共 {sum(counts.values())} 个配置、{len(rows)} 条目标记录、{len(shapes)} 组指令形状。80% 档有 {limited['80']} 条受限，100% 档有 {limited['100']} 条受限。两档针对相同工作量，不能重复累加。
- [第 01 步回归]({folder}/02_regression.csv) 按原输出块范围核对 6 个算例的 MAC、峰值、目标吞吐及周期预算，{sum(float(r['delta'])==0 for r in reg)}/{len(reg)} 项一致。64×64 输出块的预算仍为 10,240 周期。
- [测试]({folder}/02_tests.txt) 为 `{tests['summary']}`。覆盖小矩阵逐条枚举、分块尾部、守恒、利用率范围、对照组、目标边界及 CSV 复读。[运行清单]({folder}/02_manifest.json) 保存版本和文件摘要。

在 `analysis/roofline/` 运行的入口和入口内的测试命令如下。复跑须使用有第 01 步输入且未写入本步产物的新轮次。

```bash
{record['command']}
{tests['command']}
```

**局限**　假设阵列每拍能接收一组新输入，同拍不拼接多条矩阵指令，跨拍归约能保留必要精度。未模拟指令等待、累加依赖、流水线填充、存储和数据供给，未测 RTL。通过形状检查仅说明几何上允许该吞吐。此处没有可持续带宽结论。

**下一步输入**　第 03 步需同轮 01 配置与回归数据、02 配置与整层周期预算、计划 §4.1–4.3。指定 1024³ FP16、64³ 分块、TE=32、方案 A、全双缓冲。请按新分块重新核对指令分解与预算后再关联 8 组阵列。第 02 步的指定实验全部运行。
"""
    (run.reports / "02_阵列计算上界.md").write_text(text, encoding="utf-8")
