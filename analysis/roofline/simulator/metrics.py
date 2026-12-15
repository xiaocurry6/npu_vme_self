"""Only whole-layer elapsed times are subtracted."""
from math import prod, ceil


def summarize(stats, baseline, layer):
    m, n, k = layer
    expected = 2 * k * (m * ceil(n / 64) + n * ceil(m / 64)) + 4 * m * n
    if (
        stats["R"] != expected
        or stats["W"] != expected
        or stats["dma_in_B"] + stats["dma_out_B"] != expected
    ):
        raise ArithmeticError("traffic conservation failed")
    t = stats["cycles"]
    if (
        stats["compute"] + stats["input_wait"] + stats["prefetch_drain_tail"]
        != stats["segment_cycles"]
    ):
        raise ArithmeticError("segment accounting")
    banks = {key: v for key, v in stats.items() if key.startswith("bank")}
    busy = max(banks, key=banks.get)
    mac = prod(layer)
    return dict(
        mac=mac,
        cycles=t,
        baseline_cycles=baseline["cycles"],
        extra_cycles=t - baseline["cycles"],
        utilization=mac / (t * 128),
        target_met=mac >= 102.4 * t,
        layer_deadline=mac / 102.4,
        latest_completion=t,
        deadline_misses=stats["misses"],
        max_segment_late=stats["max_late"],
        conflict_rate=stats["conflicts"] / stats["words"],
        busiest_port=busy,
        busy_fraction=banks[busy] / t,
        read_B_per_cycle=expected / t,
        write_B_per_cycle=expected / t,
        outstanding=0,
        stale=0,
        **{
            k: stats[k]
            for k in (
                "R",
                "W",
                "words",
                "conflicts",
                "word_wait",
                "source_hold",
                "queue_hold",
                "slice_hold",
                "input_wait",
                "prefetch_drain_tail",
                "compute",
                "port_lb",
                "source_lb",
                "startup_cycles",
                "single_load_cycles",
                "segment_cycles",
                "store_cycles",
                "drain_cycles",
                "steady",
            )
        },
    )


def paired(row, real, ideal):
    """Both executions must retire the same payload and physical fragments."""
    mac = int(row["M"]) * int(row["N"]) * int(row["K"])
    peak = int(row["D"]) ** 2 * int(row["P_K"])
    for st in (real, ideal):
        for k in (
            "R",
            "W",
            "ara_B",
            "dma_in_B",
            "dma_out_B",
            "words",
            "beats",
            "compute",
            "partial_writes",
            "short_beats",
            "unaligned",
            "split_beats",
        ):
            if st[k] != ideal[k]:
                raise ArithmeticError(k)
        if (
            st["R"] != int(row["spm_read_B"])
            or st["W"] != int(row["spm_write_B"])
            or st["ara_B"] != int(row["ara_load_B"]) + int(row["ara_store_B"])
            or st["dma_in_B"] != int(row["dma_in_B"])
            or st["dma_out_B"] != int(row["dma_out_B"])
            or st["compute"] + st["input_wait"] + st["prefetch_drain_tail"]
            != st["segment_cycles"]
        ):
            raise ArithmeticError("step 12 traffic or stage mismatch")
    t = real["cycles"]
    return dict(
        cycles=t,
        ideal_cycles=ideal["cycles"],
        extra_cycles=t - ideal["cycles"],
        utilization=mac / (t * peak),
        target_met=mac * 5 >= 4 * t * peak,
        deadline_misses=real["misses"],
        max_late=real["max_late"],
        ideal_misses=ideal["misses"],
        dma_rate=(real["dma_in_B"] + real["dma_out_B"]) / t,
        vlsu_rate=real["ara_B"] / t,
        conflict_rate=real["conflicts"] / real["words"],
        outstanding=0,
        **{
            k: real[k]
            for k in "R W dma_in_B dma_out_B ara_B beats words split_beats unaligned short_beats partial_writes conflicts word_wait queue_hold source_hold input_wait compute startup_cycles steady store_cycles drain_cycles segment_cycles prefetch_drain_tail".split()
        }
    )


def fabric_metrics(s, hist, row, scenario, cfg):
    from models.interconnect import Fabric

    fabric = Fabric(cfg["topology"], cfg["dma"] // 8, cfg["ddr"] // 8, cfg["controller_B"])
    t = s["cycles"]
    n = sum(hist.values())
    if n * cfg["cpu_request_B"] != s["payload_cpu"]:
        raise ArithmeticError("CPU traffic")

    def quantile(p):
        acc = 0
        for value, count in sorted(hist.items()):
            acc += count
            if acc >= ceil(p * n / 100):
                return value

    layer = scenario == "gemm"
    mac = prod(int(row[k]) for k in "MNK")
    peak = int(row["D"]) ** 2 * int(row["P_K"])
    util = mac / (peak * t) if layer else None
    paths = fabric.describe()
    ddr = s["bytes_memory"]
    spm = sum(s["bytes_" + k + "_" + d] for k in ("private", "spm") for d in "RW")
    if ddr != s["payload_cpu"] + s["payload_dma"] + (
        s["payload_vlsu"] if scenario == "three" else 0
    ) or spm != s["payload_dma"] + (s["payload_vlsu"] if layer else 0):
        raise ArithmeticError("target traffic")
    busy = {k[5:]: v / t for k, v in s.items() if k.startswith("busy_")}
    ctrl = ceil(fabric.ddr / fabric.controller)
    busy["controller"] = s["busy_memory"] * ctrl / t
    if max(busy.values()) > 1 + 1e-9:
        raise ArithmeticError("channel utilization")
    check = max(busy, key=busy.get)

    def wire(name):
        return sum(s["wire_" + name + "_" + d] for d in "RW")

    if s["payload_dma"] > t * paths["dma_path_roof"] + 1e-9 or s["payload_vlsu"] > 16 * t:
        raise ArithmeticError("source limit")
    result = dict(
        **paths,
        cycles=t,
        mac_per_cycle=mac / t if layer else None,
        utilization=util,
        deadline_misses=s["misses"] if layer else None,
        max_late=s["max_late"] if layer else None,
        dma_payload_B=s["payload_dma"],
        dma_rate=s["payload_dma"] / t,
        ddr_B=ddr,
        ddr_wire_B=s["wire_memory"],
        spm_B=spm,
        spm_wire_B=wire("spm") + wire("private"),
        vlsu_B=s["payload_vlsu"],
        vlsu_rate=s["payload_vlsu"] / t,
        cpu_requests=n,
        cpu_B=s["payload_cpu"],
        cpu_mean=sum(x * y for x, y in hist.items()) / n if n else None,
        cpu_p95=quantile(95),
        cpu_p99=quantile(99),
        cpu_max=max(hist, default=None),
        cpu_max_wait=s["cpu_max_wait"] if n else None,
        max_channel=check,
        max_occupancy=busy[check],
        outstanding_end=0,
        **{
            k: s[k]
            for k in "requests retired dma_bursts short_bursts page_splits turns bank_wait bank_conflicts bank_hold credit_hold fifo_hold vlsu_wait contested arb_max compute".split()
        }
    )
    for k in ["AR", "AW", "B", "memory", "controller"] + [
        a + "_" + d
        for a in ("cpu", "system", "external", "local", "ddr_target", "private", "spm")
        for d in "RW"
    ]:
        result["occ_" + k] = busy.get(k, 0)
        if "_" in k:
            result["beats_" + k] = s["busy_" + k]
            result["valid_" + k] = s["bytes_" + k]
    for ch in ("spm", "private"):
        for suffix in ("AR", "AW", "B"):
            result["occ_" + ch + "_" + suffix] = busy.get(ch + "_" + suffix, 0)
    for k in ("dma_R_bytes", "dma_W_bytes"):
        if s[k] > paths["dma_direction_roof"] * t:
            raise ArithmeticError("DMA direction limit")
    if layer:
        result["P_roof"] = min(
            peak,
            mac * paths["dma_direction_roof"] / max(s["dma_R_bytes"], s["dma_W_bytes"]),
            mac * paths["dma_path_roof"] / s["payload_dma"],
            mac * 16 / s["payload_vlsu"],
            mac * min(fabric.controller, fabric.ddr) / ddr,
        )
        if result["mac_per_cycle"] > result["P_roof"] + 1e-8:
            raise ArithmeticError("roof")
    else:
        result["P_roof"] = None
    return result
