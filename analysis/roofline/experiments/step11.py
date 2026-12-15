"""Round two: fixed tilings, independent DMA and VLSU service rates."""
import argparse
import csv
import hashlib
import json
import os
import subprocess
from itertools import product
from math import ceil
from pathlib import Path

import yaml
from matplotlib.figure import Figure

from experiments.common import ROOT, Run, fingerprint, write_csv
from experiments.plots import save_svg
from models import feed, roofline

CONFIG = ROOT / "configs/asymmetric.yaml"
PLAN = ROOT / "../../plan/GEMM_Roofline分析计划.md"


def check(ok, why):
    if not ok:
        raise ValueError(why)


def source(path=CONFIG):
    cfg = yaml.safe_load(path.read_text())
    old = ROOT / "results" / cfg["base_run_id"]
    paths = [path, PLAN]
    conf = {}
    for step, name in [
        ("04", "traffic"),
        ("05", "profiles"),
        ("08", "timing"),
        ("09", "sensitivity"),
        ("10", "summary"),
    ]:
        mf = old / f"{step}_manifest.json"
        m = json.loads(mf.read_text())
        check(m["run_id"] == old.name and m["checks"]["passed"], step)
        paths.append(mf)
        for suffix in ("config.yaml", name + ".csv"):
            p = old / f"{step}_{suffix}"
            check(m["artifact_sha256"][str(p.relative_to(ROOT))] == fingerprint(p), p)
            paths.append(p)
        conf[step] = yaml.safe_load((old / f"{step}_config.yaml").read_text())
        for key, sha in m["input_sha256"].items():
            if key in ("../../plan/" + PLAN.name, "models/feed.py", "models/roofline.py"):
                rel = (ROOT / key).resolve().relative_to(ROOT.parents[1])
                data = subprocess.check_output(
                    ["git", "show", cfg["archive_revision"] + ":" + str(rel)], cwd=ROOT
                )
                check(hashlib.sha256(data).hexdigest() == sha, key)
    review = old / "p1_review.csv"
    cfg["p1_review"] = "missing"
    if review.is_file():
        with review.open() as f:
            records = list(csv.DictReader(f))
        check(records, "empty review")
        cfg["p1_review"] = dict(rows=len(records), fields=list(records[0]))
        paths.append(review)

    def get(step, name, key, value):
        with (old / f"{step}_{name}.csv").open() as f:
            (row,) = [r for r in csv.DictReader(f) if r[key] == value]
        check(row["run_id"] == old.name, value)
        return row

    two = cfg["controls"]["two"]["base_case_id"]
    four = cfg["controls"]["four"]["base_case_id"]
    timing = get("08", "timing", "case_id", two)
    other = get("09", "sensitivity", "case_id", four)
    summary = get("10", "summary", "case_id", two + "_u80")
    ref = get("04", "traffic", "case_id", "dma_fp16_d8_p2_u80_reuse_local")
    profile = get("05", "profiles", "profile_id", "p05254")
    check(
        conf["10"]["primary"] == "two"
        and conf["08"]["cases"]["two"] == timing["layout_id"]
        and summary["step05_id"] == timing["layout_id"].split("_")[0]
        and timing["cycles"] == summary["cycles"],
        "two",
    )
    check(conf["09"]["block"] == [64] * 3 and other["axis"] == "base", "four")
    for name, r in (("two", timing), ("four", other)):
        c = cfg["controls"][name]
        check(all(str(v) == r[k] for k, v in (cfg["fixed"] | c).items() if k in r), "control")
        check(
            r["precision"] == cfg["precision"] == "FP16->FP32" and r["policy"] == "striped",
            "precision/layout",
        )
    check([cfg["controls"][n]["B_offset_B"] for n in ("two", "four")] == [16, 0], "offset")
    check(
        all(
            int(x) == 68 * 2**20
            for x in (ref["dma_B"], profile["dma_B"], timing["R"], timing["W"], other["dma_B"])
        )
        and float(summary["dma_min"]) == float(profile["dma_B_per_cycle"]) == 6.8,
        "baseline volumes",
    )
    model = conf["05"]
    rtl = model["rtl"]
    check(
        rtl == conf["04"]["rtl"]
        and cfg["NrLanes"] == rtl["NrLanes"] == 4
        and cfg["VLEN_bit"] == rtl["VLEN_bit"] == 4096
        and cfg["vlsu"]["width_bit"] == rtl["port_bit"] == 128,
        "VLSU",
    )
    check(
        all(model["assumptions"][k] == cfg["fixed"][k] for k in ("spm_mode", "vrf_mode")), "reuse"
    )
    cfg["old_timing"] = {
        k: timing[k]
        for k in (
            "cycles",
            "startup_cycles",
            "steady",
            "store_cycles",
            "drain_cycles",
            "deadline_misses",
            "max_segment_late",
        )
    }
    return cfg, model, paths


def scan(run_id, cfg, model):
    rows = []
    fixed = cfg["fixed"]
    v = cfg["vlsu"]
    dma = cfg["dma"]
    for M, N, K in cfg["layers"]:
        for name, c in cfg["controls"].items():
            mb, nb, kb = fixed["M_b"], fixed["N_b"], c["K_b"]
            blocks = M // mb * (N // nb)
            params = dict(model, layer=[M, N, K])
            plan, a = roofline.setup(params, mb, nb, kb, fixed["TE"], fixed["strategy"], "none")
            copies = tuple(map(int, fixed["copies"]))
            q, ws, segments = roofline.block(plan, a, [copies], fixed["spm_mode"])
            check(
                segments == K // kb and q["partial_read_B"] == q["partial_write_B"] == 0, "segments"
            )
            spm = c["banks"] * fixed["word_bits"] // 8
            for d, pk in product(cfg["D"], cfg["P_K"]):
                p, _ = roofline.demand(params, plan, q, d, pk, 100)
                mac = p["block_mac"] * blocks
                step_mac = p["block_mac"] // segments
                common = dict(
                    run_id=run_id,
                    base_run_id=cfg["base_run_id"],
                    control=name,
                    **c,
                    scope="layer",
                    M=M,
                    N=N,
                    K=K,
                    precision=cfg["precision"],
                    D=d,
                    P_K=pk,
                    **fixed,
                    spm_reserved_B=ws[copies]["spm_reserved_B"],
                    vlsu_B=blocks * (q["ara_load_B"] + q["ara_store_B"]),
                    mac=mac,
                    peak=p["peak_mac_per_cycle"],
                    blocks=blocks,
                    segments_per_block=segments,
                    segment_MAC=step_mac,
                    **{
                        k: blocks * q[k]
                        for k in (
                            "dma_in_B",
                            "dma_out_B",
                            "dma_B",
                            "ara_load_B",
                            "ara_store_B",
                            "spm_total_B",
                        )
                    },
                    vrf_effective=model["rtl"]["NrLanes"]
                    * model["rtl"]["banks_per_lane"]
                    * model["rtl"]["ELEN_bit"]
                    // 8,
                    array_effective=p["array_peak_B_per_cycle"],
                )
                for ve, de in product(v["efficiency_pct"], dma["efficiency_pct"]):
                    vl = feed.link(v["width_bit"], v["request_B"], efficiency_pct=ve)
                    previous = None
                    for w, req in sorted(dma["request_B_by_width"].items()):
                        dl = feed.link(w, req, efficiency_pct=de)
                        rates = roofline.asymmetric(p, dl, vl, spm)
                        key = f"{name}_k{K}_d{d}p{pk}_v{ve}_e{de}_w{w}"
                        row = dict(
                            **common,
                            case_id=key,
                            parent_case_id=previous["case_id"] if previous else "",
                            dma_eta_control=key.replace(f"_e{de}_", "_e50_") if de != 50 else "",
                            vlsu_eta_control=key.replace(f"_v{ve}_", "_v100_") if ve != 100 else "",
                            **rates,
                            limit_change=(
                                ""
                                if not previous or previous["limit"] == rates["limit"]
                                else previous["limit"] + "->" + rates["limit"]
                            ),
                        )
                        for pct in cfg["targets_pct"]:
                            row.update(roofline.requirements(p, rates, pct))
                            row[f"segment_budget{pct}"] = step_mac * 100 / (pct * row["peak"])
                        # Isolated service bounds. No ordering or contention simulated.
                        segment_in = q["dma_in_B"] // segments
                        row.update(
                            prefetch_lb=ceil(segment_in / dl["effective"]),
                            steady_segment_lb=step_mac / row["P_roof"],
                            store_lb=ceil(q["ara_store_B"] / vl["effective"]),
                            drain_lb=ceil(q["dma_out_B"] / dl["effective"]),
                        )
                        rows.append(row)
                        previous = row
    # Capacity is fixed within each control. Preserve both ends of the 80% cut.
    for name, layer, d, pk in product(cfg["controls"], cfg["layers"], cfg["D"], cfg["P_K"]):
        group = [
            r for r in rows if (r["control"], r["K"], r["D"], r["P_K"]) == (name, layer[2], d, pk)
        ]
        for r in group:
            r["selection_reason"] = ""
        for passed, reason in ((True, "fixed_capacity_min_dma"), (False, "closest_failure")):
            options = [r for r in group if r["pass_bound80"] == passed]
            if options:
                candidate = min(
                    options,
                    key=lambda r: (
                        r["gap_MAC_per_cycle80"],
                        r["dma_effective"],
                        r["dma_width_bit"],
                        r["vlsu_effective"],
                    ),
                )
                candidate["selection_reason"] = reason
    return rows


def validate(rows):
    idx = {r["case_id"]: r for r in rows}
    check(len(rows) == len(idx) == 576, "incomplete or duplicate grid")
    for r in rows:
        check(
            r["dma_B"]
            == r["ara_load_B"] + r["ara_store_B"]
            == (68 if r["K"] == 1024 else 20) * 2**20,
            "bytes",
        )
        check(
            r["P_roof"] <= r["peak"] and r["pass_bound80"] == (r["u_roof"] >= 0.8 - 1e-12), "bound"
        )
        for ref in ("dma_eta_control", "vlsu_eta_control"):
            check(not r[ref] or r[ref] in idx, "missing control")
        if r["parent_case_id"]:
            check(idx[r["parent_case_id"]]["P_roof"] <= r["P_roof"], "width regression")
    return dict(
        planned=576,
        actual=len(rows),
        uncovered=0,
        failed80=sum(not r["pass_bound80"] for r in rows),
        passed80=sum(r["pass_bound80"] for r in rows),
        passed100=sum(r["pass_bound100"] for r in rows),
    )


def chart(rows, path):
    fig = Figure(figsize=(14, 11))
    fig.subplots_adjust(left=0.11, right=0.92, bottom=0.10, top=0.87, hspace=0.44, wspace=0.25)
    fig.suptitle(
        "FP16   /   DMA width and serial VLSU service   ·   utilization ceiling", fontsize=18
    )
    fig.text(
        0.5,
        0.922,
        "Rows: D / PK / VLSU efficiency (%)      ·      Columns: DMA width (bit) / efficiency (%)      ·      11_bandwidth.csv",
        ha="center",
    )
    legend = {"dma": "D", "vlsu": "V", "spm": "S", "vrf": "R", "array": "A", "shape": "C"}
    for ax, (name, K) in zip(fig.subplots(2, 2).flat, product(("two", "four"), (1024, 256))):
        table = {
            (
                r["D"],
                r["P_K"],
                r["vlsu_efficiency_pct"],
                r["dma_width_bit"],
                r["dma_efficiency_pct"],
            ): r
            for r in rows
            if r["control"] == name and r["K"] == K
        }
        ys = sorted({k[:3] for k in table})
        xs = sorted({k[3:] for k in table})
        grid = [[table[y + x] for x in xs] for y in ys]
        im = ax.imshow(
            [[100 * r["u_roof"] for r in line] for line in grid],
            aspect="auto",
            cmap="RdYlGn",
            vmin=0,
            vmax=100,
        )
        for i, line in enumerate(grid):
            for j, r in enumerate(line):
                label = "".join(legend[k] for k in r["limit"].split("|"))
                ax.text(
                    j,
                    i,
                    label,
                    ha="center",
                    va="center",
                    fontsize=8,
                    color="white" if r["u_roof"] > 0.82 or r["u_roof"] < 0.25 else "#202124",
                )
        for pos in (3.5, 7.5):
            ax.axvline(pos, color="white")
        for pos in (2.5, 5.5, 8.5):
            ax.axhline(pos, color="white")
        ax.set_xticks(range(len(xs)), [f"{w}\n{e}%" for w, e in xs], fontsize=8)
        ax.set_yticks(range(len(ys)), [f"{d} / {k} / {e}%" for d, k, e in ys], fontsize=9)
        ax.set_title(f"1024 × 1024 × {K}    ·    {name} banks    ·    K block {grid[0][0]['K_b']}")
    fig.colorbar(im, cax=fig.add_axes([0.94, 0.1, 0.013, 0.77]), label="Upper bound (%)")
    fig.text(
        0.5,
        0.028,
        "D  DMA     V  VLSU     S  SPM     R  VRF     A  Array input     C  Shape     ·     Multiple letters indicate tied limits",
        ha="center",
    )
    save_svg(fig, path)


def report(run, cfg, rows, stats):
    old = cfg["base_run_id"]
    timing = cfg["old_timing"]
    review = (
        "未找到 p1_review.csv，无法与该补充实验对照。" if cfg["p1_review"] == "missing" else "已读取 P1 补充表，纳入输入哈希。"
    )
    lines = [
        f"""# 第 11 步 · 固定 VLSU 的非对称访存带宽

**16×16、P_K=1 在 1024³ 下达到整层 80% 至少需要 85% 的 VLSU 效率。** 此时 DMA 也需 13.6 B/周期。128 bit 在扫描中仅 90% 档通过这项要求，256 bit 从 65% 起，512 bit 全部通过。K=256 时两条通路各需 16 B/周期，VLSU 只能取 100%。16×16、P_K=2 两种负载均超过 VLSU 物理上限，保留给第 12 步探索更高复用。

## 范围与来源

本轮 {run.id}。只读基线 {old}，核对 04 流量、05 分块供数、08 时序、09 方阵与 10 选型的配置和结果。旧规划和旧模型按 Git 存档 {cfg['archive_revision'][:12]} 校验。[清单](../../results/{run.id}/11_manifest.json) 保存命令和输入哈希。{review}

固定 4 Lane、VLEN 4096 bit、FP16→FP32、TE32、A 策略、独立 MN 输出块、块内复用、VRF 局部保留、C 初始为零、全双缓冲。128 KiB，128 bit 1RW 按字交织。two 源自 two_concurrent_banks，64×64×128、2 Bank、B 偏移 16 B。four 源自 square_FP16_8_2，64³、4 Bank、零偏移。各自在固定分块内比较位宽。base_case_id 指向原始对照，parent_case_id 指向同效率的上一档位宽。

2 对照 × 2 负载 × 4 阵列 × 3 VLSU 效率 × 3 DMA 位宽 × 4 DMA 效率。计划 {stats['planned']}，实际 {stats['actual']}，未覆盖 {stats['uncovered']}。80% 必要条件通过 {stats['passed80']}，淘汰 {stats['failed80']}。100% 理论边界通过 {stats['passed100']}。两档目标同一行。selection_reason 在每组固定容量、负载和阵列下保留满足 80% 的最低可用 DMA 档及缺口最小的失败点。并列时优先低 DMA 带宽、窄位宽和低 VLSU 带宽。测试 {run.record['tests']['summary']}。

![各配置的上界与并列限制](../../figures/{run.id}/11_bottlenecks.svg)

## 解析核算

同频有效带宽为位宽除以 8 再乘假设效率。VLSU 按 16 B 请求，DMA 默认一拍一个物理宽度的请求。仅计有效载荷，未扣除偏移导致的拆拍、总线换向、互联与排队。整层 F=MNK，预算 T=F/(D²P_K×目标比例)，资源需求 Q/T，最低效率为需求除以物理带宽。吞吐上界取形状与各资源 F×带宽/Q 的最小值。VRF 读字加输入写回共用 256 B/周期，阵列入口假设可供 4DP_K B/周期。1RW 合计读写上限为 32 或 64 B/周期。

每个输出块装载 2K×(64+64) B，写回 4×64² B。全层 256 块，DMA 搬入/搬出与 VLSU 装载/存储一一对应，分别串行合计。K=1024 为 64+4=68 MiB，K=256 为 16+4=20 MiB。稳态完整块与整层强度相同。下表单位为 B/周期，末列为每种对照各自通过 80% 的配置数。

|K|D / P_K|80% 装载 + 存储|单通路合计 80% / 100%|最低 VLSU 效率 80% / 100%|80% 通过|
|---|---|---|---|---|---|"""
    ]
    for K, d, pk in product((1024, 256), (8, 16), (1, 2)):
        group = [r for r in rows if (r["K"], r["D"], r["P_K"], r["control"]) == (K, d, pk, "two")]
        r = group[0]
        lines.append(
            f"|{K}|{d} / {pk}|{r['load_req80']:g} + {r['store_req80']:g}|{r['dma_req80']:g} / {r['dma_req100']:g}|{r['vlsu_min_pct80']:g}% / {r['vlsu_min_pct100']:g}%|{sum(x['pass_bound80'] for x in group)}/36|"
        )
    lines.append(
        f"""
## 加宽与交接

相邻位宽有 {sum(bool(r['limit_change']) for r in rows)} 次限制集合变化。例取 1024³、16×16/1、VLSU 85%、DMA 50%，从 128 加至 256 bit 后限制从 DMA 转至 VLSU，上界由 120.47 升至 204.8 MAC/周期。512 bit 不再提高。VLSU 满速时 two 的 SPM 与 VLSU 可并列。8×8/2、VLSU 100%、DMA 50% 从 128 加到 256 bit 后达到形状与阵列入口共同上界。未出现 VRF 或阵列入口单独限制。16×16/2 在两种负载下即便 VLSU 满速仍差 11.2 和 16 B/周期。

[带宽表](../../results/{run.id}/11_bandwidth.csv) 中 req、effective、raw 和资源 gap 为 B/周期，pct 为百分数，roof 为 MAC/周期，u_roof 为比例。prefetch_lb 为首段 A/B 预取，steady_segment_lb 为按整块均摊的稳态段周期下界，store_lb 与 drain_lb 为单块 C 写回与排空的独立服务周期下界，不可直接相加。第 j 段累计期限为 j×segment_budget，j 从整层第 1 段起算。未模拟新配置逐段完成时刻。

[08 原始时序](../../results/{old}/08_timing.csv) 中 two 的首次预取 {timing['startup_cycles']} 周期、稳态块 {timing['steady']} 周期、整层写回阶段 {timing['store_cycles']} 周期、最终排空 {timing['drain_cycles']} 周期。原基线有 {timing['deadline_misses']} 段超期，最大 {timing['max_segment_late']} 周期。解析上界不能保证实际达标。下一步输入为本表、[配置](../../results/{run.id}/11_config.yaml) 和第一轮 02–05 形状、工作集、事件及分块规则。未执行第 12–15 步及 RTL 验证。"""
    )
    (run.reports / "11_非对称访存带宽.md").write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    cfg, model, paths = source(args.config.resolve())
    check(args.run_id != cfg["base_run_id"], "read-only first round")
    run = Run(args.run_id, "11")
    cfg["run_id"] = run.id
    paths.extend(
        ROOT / p
        for p in (
            "experiments/step11.py",
            "experiments/common.py",
            "experiments/plots.py",
            "tests/test_step11.py",
            "models/array.py",
            "models/dma.py",
            "models/tiling.py",
            "models/working_set.py",
            "models/traffic.py",
            "models/feed.py",
            "models/roofline.py",
        )
    )
    (run.results / "11_config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    os.environ["STEP11_CONFIG"] = str(args.config.resolve())
    run.test("tests/test_step11.py")
    if run.record["tests"]["exit_code"]:
        run.finish(paths, passed=False)
        raise SystemExit(1)
    rows = scan(run.id, cfg, model)
    stats = validate(rows)
    write_csv(run.results / "11_bandwidth.csv", rows)
    chart(rows, run.figures / "11_bottlenecks.svg")
    report(run, cfg, rows, stats)
    run.finish(paths, passed=True, **stats, p1_review=cfg["p1_review"])
    print(run.manifest, stats)


if __name__ == "__main__":
    main()
