"""Analytical step 05. Factor identical blocks, never combine different designs."""
from math import ceil
from dataclasses import replace
from models import array, dma, feed, traffic
from models.tiling import Tiling
from models.working_set import working_set


def setup(cfg, m, n, k, te, strategy, keep):
    """Construct one block, plus its actual simultaneously live operand groups."""
    M, N, K = cfg["layer"]
    if M % m or N % n or K % k:
        raise ValueError("step 05 requires regular blocks")
    rtl = cfg["rtl"]
    t = Tiling(m, n, K, m, n, k, te, 2, rtl["VLEN_bit"])
    plan = dma.Plan(t, strategy, cfg["assumptions"]["order"], keep)
    rows, cols = ceil(m / te), ceil(n / te)
    if strategy != "A":
        rows, cols = min(rows, 2), min(cols, 2)
    a = cfg["windows"]
    bases = [*a["source_bases"], cfg["assumptions"]["extra_register_base"]]
    # Up to 4x1 or 1x4 tiles for A. B and C retain the step 03 subgroup order.
    groups = ceil(m / (rows * te)) * ceil(n / (cols * te))
    a = dict(
        a,
        group_tiles=[rows, cols],
        source_bases=bases[: rows + cols],
        ticks_per_segment=max(a["ticks_per_segment"], 4 * groups),
    )
    if t.lmul != 1 or rows * cols > 4:
        raise ValueError("unrepresentable operands")
    for shape in t.instructions():
        feed.register_groups(shape, rtl, a)
    return plan, a


def trace(plan, a, count=1, mode="reuse"):
    """Repeated blocks in one output row, with the step 04 overlap assumptions."""
    t = plan.tile
    moves, segments = dma.generate(replace(plan, tile=replace(t, N=count * t.N)))
    buffers, _ = working_set(moves)
    case = dict(TE=t.TE, K=t.K, strategy=plan.strategy, input_B=2, output_B=4)
    events = traffic.windows(segments, moves, buffers, case, mode, a)
    return events, moves, len(segments) // count


def block(plan, a, copies, mode="reuse"):
    t = plan.tile
    events, moves, epochs = trace(plan, a, mode=mode)
    q = traffic.totals(events)
    if q["dma_B"] != dma.totals(moves)["dma_B"]:
        raise ArithmeticError("input or drain was counted twice")
    if (plan.strategy != "C" or plan.keep == "AB") and q["dma_B"] != dma.closed_form(plan):
        raise ArithmeticError("independent block mismatch")
    # Three successive epochs of output blocks include the ping-pong wrap.
    repeated, _ = dma.generate(replace(plan, tile=replace(t, N=3 * t.N)))
    sizes = {}
    for c in copies:
        _, ws = working_set(repeated, tuple(c))
        sizes[tuple(c)] = {
            f: ws[f] for f in ("slot_A_B", "slot_B_B", "slot_C_B", "spm_reserved_B", "spm_peak_B")
        }
    return q, sizes, epochs


def demand(cfg, plan, q, d, pk, u):
    """All intensities use the same block. Repetition leaves every ratio unchanged."""
    t = plan.tile
    work, groups = array.analyze(t, d, pk)
    target, budget, possible = work.target(u)
    rtl = cfg["rtl"]
    local = feed.feed(
        {s: n for s, (n, _) in groups.items()},
        d,
        pk,
        plan.input_B,
        float(budget),
        cfg["assumptions"]["vrf_mode"],
        rtl,
    )
    port = rtl["port_bit"] // 8
    vrf_limit = rtl["NrLanes"] * rtl["banks_per_lane"] * rtl["ELEN_bit"] // 8
    volumes = {
        k: q[k + "_B"]
        for k in ("dma", "ara_load", "ara_store", "spm_read", "spm_write", "spm_total")
    }
    volumes.update(
        vrf_read=local["vrf_read_B"],
        vrf_rw=local["vrf_word_read_B"] + q["ab_load_B"],
        array_input=local["array_input_B"],
    )
    limits = dict(
        ara_load=port,
        ara_store=port,
        vrf_rw=vrf_limit,
        spm_total=cfg["assumptions"]["spm_ceiling_B_per_cycle"],
    )
    profile = dict(
        block_mac=work.mac,
        block_ideal_cycles=work.cycles,
        block_budget_cycles=float(budget),
        peak_mac_per_cycle=work.peak,
        target_mac_per_cycle=float(target),
        shape_roof=float(work.p_shape),
        matrix_tile_B=16 * t.TE**2,
        local_stage_B=local["local_stage_B"],
        array_peak_B_per_cycle=local["array_peak_B_per_cycle"],
        ara_serial_over_port=q["ara_load_B"] + q["ara_store_B"] > port * budget,
    )
    for name, amount in volumes.items():
        profile[f"{name}_mac_per_B"] = work.mac / amount
        profile[f"{name}_B_per_cycle"] = float(amount / budget)
    reasons = [] if possible else ["shape"]
    for name, limit in limits.items():
        profile[name + "_roof"] = work.mac * limit / volumes[name]
        if volumes[name] > limit * budget:
            reasons.append(name)
    return profile, reasons


def screen(profile, reasons, bw):
    """Known roofs only. Capacity is a separate predicate, not a performance roof."""
    roofs = {k[:-5]: v for k, v in profile.items() if k.endswith("_roof")}
    roofs["dma"] = bw * profile["dma_mac_per_B"]
    p = min(roofs.values())
    failed = list(reasons)
    if bw < profile["dma_B_per_cycle"]:
        failed.append("dma")
    return (
        dict(
            dma_roof=roofs["dma"],
            P_roof=p,
            u_roof=p / profile["peak_mac_per_cycle"],
            bottleneck="|".join(k for k, v in roofs.items() if v == p),
        ),
        failed,
    )


def single_c(events, epochs, ticks, copies):
    """Illustrative single-C schedule with a separate drain before C reuse.

    Keep computation and C transfers separate. For 221 prefetch during previous
    compute, even across output blocks. For 111 reserve an input slot first.
    """
    from collections import defaultdict

    by_epoch = defaultdict(list)
    for e in events:
        if e["block_id"] == 0:
            by_epoch[e["epoch"]].append(e)
    result = []
    now = 0
    previous = None
    first = None
    for epoch in range(1, epochs + 1):
        rows = by_epoch[epoch]
        pre = [e for e in rows if e["action"] == "dma_in"]
        if pre:
            if copies[0] == 1:
                result.extend(dict(e, start_tick=now, end_tick=now + ticks) for e in pre)
                now += ticks
            elif previous:
                result.extend(dict(e, start_tick=previous[0], end_tick=previous[1]) for e in pre)
            else:
                first = pre
        groups = sorted({e["group_id"] for e in rows if e["group_id"] >= 0})
        width = ticks // len(groups)
        start = now
        for g in groups:
            for phase in ("restore", "compute", "spill", "final_store"):
                part = [e for e in rows if e["group_id"] == g and e["phase"] == phase]
                if part:
                    end = now + (width if phase == "compute" else width // 2)
                    result.extend(dict(e, start_tick=now, end_tick=end) for e in part)
                    now = end
        previous = (start, now)
        for e in rows:
            if e["action"] == "dma_out":
                result.append(dict(e, start_tick=now, end_tick=now + ticks))
                now += ticks
    # Close the periodic boundary with next block's identical first prefetch.
    if first:
        result.extend(dict(e, start_tick=previous[0], end_tick=previous[1]) for e in first)
    return result, now


def handover(plan, a, copies, cfg):
    """Return logical intervals and ticks per complete output block."""
    double = copies[2] == 2
    events, _, epochs = trace(plan, a, 3 if double else 1)
    ticks = a["ticks_per_segment"]
    period = ticks * epochs
    if not double:
        events, period = single_c(events, epochs, ticks, copies)
    spans = traffic.intervals(events, cfg["rtl"]["port_bit"] // 8, a["dma_request_B"])
    compute = sum(
        e["end_tick"] - e["start_tick"]
        for e in events
        if e["phase"] == "compute" and e["tensor"] == "A" and e["block_id"] == 0
    )
    return spans, period, compute / period


def asymmetric(profile, dma_link, vlsu_link, spm_rate):
    """Serial payload budgets for DMA and VLSU. Profile ratios are per output block."""
    peak = profile["peak_mac_per_cycle"]
    rates = dict(
        dma=dma_link["effective"],
        vlsu=vlsu_link["effective"],
        spm=spm_rate,
        array=profile["array_peak_B_per_cycle"],
    )
    intensities = dict(
        dma=profile["dma_mac_per_B"],
        vlsu=1 / (1 / profile["ara_load_mac_per_B"] + 1 / profile["ara_store_mac_per_B"]),
        spm=profile["spm_total_mac_per_B"],
        array=profile["array_input_mac_per_B"],
    )
    roofs = dict(shape=profile["shape_roof"], vrf=profile["vrf_rw_roof"])
    roofs.update({k: v * intensities[k] for k, v in rates.items()})
    p = min(roofs.values())
    result = dict(
        P_roof=p,
        u_roof=p / peak,
        limit="|".join(k for k, v in roofs.items() if abs(v - p) < 1e-9),
    )
    result.update({k + "_roof": v for k, v in roofs.items()})
    for name, channel in (("dma", dma_link), ("vlsu", vlsu_link)):
        result.update({name + "_" + k: v for k, v in channel.items()})
    result["spm_effective"] = spm_rate
    return result


def requirements(profile, channels, pct):
    """B/cycle requirements, efficiency thresholds in percent and positive deficits."""
    target = profile["peak_mac_per_cycle"] * pct / 100
    result = {}
    for key, field in (
        ("dma", "dma"),
        ("load", "ara_load"),
        ("store", "ara_store"),
        ("vrf", "vrf_rw"),
        ("array", "array_input"),
        ("spm", "spm_total"),
    ):
        result[key + "_req"] = round(target / profile[field + "_mac_per_B"], 12)
    result["vlsu_req"] = round(result["load_req"] + result["store_req"], 12)
    for key in ("dma", "vlsu"):
        result[key + "_min_pct"] = 100 * result[key + "_req"] / channels[key + "_raw"]
    for key in ("dma", "vlsu", "spm"):
        result[key + "_gap"] = max(0, result[key + "_req"] - channels[key + "_effective"])
    result.update(
        pass_bound=channels["P_roof"] + 1e-9 >= target,
        gap_MAC_per_cycle=max(0, target - channels["P_roof"]),
    )
    return {
        k + str(pct): round(v, 12) if isinstance(v, float) else v for k, v in result.items()
    }


def typed_block(cfg, dims, strategy, keep, size):
    """One regular output block. Reject nonregular grids instead of padding tails."""
    from models.tiling import resident_registers

    m, n, k, te = dims
    M, N, K = cfg["layer"]
    if M % m or N % n or K % k:
        raise ValueError("nonregular grid")
    t = Tiling(m, n, K, m, n, k, te, 4 // size, cfg["rtl"]["VLEN_bit"])
    group, bases = resident_registers(t, strategy, cfg["rtl"]["vrf_registers"])
    groups = ceil(m / (group[0] * te)) * ceil(n / (group[1] * te))
    a = dict(
        cfg["windows"],
        group_tiles=group,
        source_bases=bases,
        ticks_per_segment=max(cfg["windows"]["ticks_per_segment"], 4 * groups),
    )
    plan = dma.Plan(t, strategy, "MN", keep, size)
    events, epochs = traffic.logical_requests(plan, a)
    return plan, a, traffic.totals(events), epochs


def scheduled_requests(plan, a, copies):
    """Logical ticks for one single-C period or three ping-pong blocks."""
    from models.working_set import block_allocations

    double = copies[2] == 2
    events, epochs = traffic.logical_requests(plan, a, 3 if double else 1)
    buffers, _ = block_allocations(plan, copies)
    period = epochs * a["ticks_per_segment"]
    if not double:
        events, period = single_c(events, epochs, a["ticks_per_segment"], copies)
        # The periodic first prefetch belongs to the previous period.
        for e in events:
            if copies[0] == 2 and e["epoch"] == 1 and e["action"] == "dma_in":
                e["start_tick"] -= period
                e["end_tick"] -= period
    alloc = {b["allocation_id"]: b for b in buffers}
    spans = {}
    for e in events:
        aid = e["allocation_id"]
        e["slot"] = alloc[aid]["slot"]
        left, right = spans.get(aid, (e["start_tick"], e["end_tick"]))
        spans[aid] = min(left, e["start_tick"]), max(right, e["end_tick"])
    for e in events:
        aid = e["allocation_id"]
        e["live_from"], e["live_until"] = spans[aid]
        e["slot_B"] = alloc[aid]["slot_B"]
    return events, period
