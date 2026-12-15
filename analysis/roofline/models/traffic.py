"""SPM transactions and analytical demand windows. No SRAM service or arbitration."""

from collections import Counter, defaultdict
from fractions import Fraction
from math import ceil

# Direction is always from the SPM's perspective.
ACTIONS = {
    "dma_in": ("DMA", "W"),
    "ara_load": ("Ara", "R"),
    "ara_store": ("Ara", "W"),
    "dma_out": ("DMA", "R"),
}


def windows(segments, moves, buffers, case, mode, assumptions):
    """One logical event describes a repeated, strided rectangle in one allocation."""
    if mode not in ("reuse", "reload"):
        raise ValueError(mode)
    t = assumptions["ticks_per_segment"]
    te, s, c = (int(case[x]) for x in ("TE", "input_B", "output_B"))
    gm, gn = (n * te for n in assumptions["group_tiles"])
    events = {int(e["event_id"]): e for e in moves}
    slots = {b["allocation_id"]: b for b in buffers}
    output = {int(e["block_id"]): e for e in moves if e["tensor"] == "C"}
    origin = {}
    for e in moves:
        origin.setdefault(e["allocation_id"], (int(e["row0"]), int(e["col0"])))
    result = []

    def emit(
        action, phase, e, epoch, start, end, row, col, rows, cols, repeat, dependencies, group=-1
    ):
        aid = e["allocation_id"]
        buf = slots[aid]
        tensor = e["tensor"]
        stride = int(buf["row_stride_B"])
        unit = c if tensor == "C" else s
        r0, c0 = origin[aid]
        offset = (row - r0) * stride + (col - c0) * unit
        width = cols * unit
        if (
            row < r0
            or col < c0
            or (col - c0) * unit + width > stride
            or offset + (rows - 1) * stride + width > int(buf["valid_B"])
        ):
            raise ValueError(f"rectangle outside {aid}")
        if not int(buf["alloc_epoch"]) * t <= start < end <= int(buf["release_epoch"]) * t:
            raise ValueError(f"invalid lifetime {aid} [{start},{end})")
        if any(result[i]["end_tick"] > start for i in dependencies):
            raise ValueError(f"unready dependency for {aid}")
        source, direction = ACTIONS[action]
        idx = len(result)
        # Compute is a dependency marker, not a fifth SPM action.
        compute_dep = ""
        if action == "ara_store":
            compute_dep = f"{epoch}.{group}"
        elif phase == "compute" and case["strategy"] != "B" and k0:
            compute_dep = f"{epoch-1}.{group}"
        result.append(
            dict(
                window_id=idx,
                block_id=block,
                epoch=epoch,
                group_id=group,
                phase=phase,
                action=action,
                source=source,
                direction=direction,
                tensor=tensor,
                allocation_id=aid,
                slot=buf["slot"],
                dma_event_id=e["event_id"],
                offset_B=offset,
                rows=rows,
                row_B=width,
                row_stride_B=stride,
                repeat=repeat,
                length_B=rows * width * repeat,
                start_tick=start,
                end_tick=end,
                depends_on="|".join(map(str, dependencies)),
                compute_dependency=compute_dep,
                prior_allocation=buf["previous_allocation_id"],
            )
        )
        return idx

    dma_in = {}
    partial = {}
    final = defaultdict(list)
    for segment in segments:
        epoch, block, m0, n0, k0, m, n, k = (
            int(segment[key]) for key in ("epoch", "block_id", "m0", "n0", "k0", "m", "n", "k")
        )
        out = output[block]
        a, b = (events[int(segment[f"event_{x}"])] for x in "AB")
        for e in (a, b):
            key = e["event_id"]
            if key not in dma_in:
                if int(e["charge_epoch"]) != epoch:
                    raise ValueError("input has no matching first use")
                dma_in[key] = emit(
                    "dma_in",
                    "prefetch",
                    e,
                    epoch,
                    (epoch - 1) * t,
                    epoch * t,
                    *(int(e[x]) for x in ("row0", "col0", "rows", "cols")),
                    1,
                    [],
                )
        # Strategy B traverses multiple resident groups per K segment. C's
        # groups are already separate epochs in step 03.
        groups = [
            (m0 + i, n0 + j, min(gm, m - i), min(gn, n - j))
            for i in range(0, m, gm)
            for j in range(0, n, gn)
        ]
        width = t // len(groups)
        if width * len(groups) != t:
            raise ValueError("group budgets require an integral tick grid")
        for g, (i, j, h, w) in enumerate(groups):
            group = int(segment["group_id"]) if case["strategy"] == "C" else g
            start = epoch * t + g * width
            # A single group has no intervening work to hide a spill/restore.
            # Reserve both transfers inside its budget for the §4.4 unit case.
            if case["strategy"] == "B" and len(groups) == 1:
                pre = assumptions["restore_fraction_of_group"]
                post = assumptions["store_fraction_of_group"]
                width = int(t / (1 + pre + post))
                start += int(width * pre)
            end = start + width
            inputs = []
            for e, col, size, opposite in ((a, i, h, w), (b, j, w, h)):
                count = ceil(opposite / te) if mode == "reload" else 1
                inputs.append(
                    emit(
                        "ara_load",
                        "compute",
                        e,
                        epoch,
                        start,
                        end,
                        k0,
                        col,
                        k,
                        size,
                        count,
                        [dma_in[e["event_id"]]],
                        group,
                    )
                )
            prev = (block, i, j)
            if case["strategy"] == "B" and k0:
                restore = int(width * assumptions["restore_fraction_of_group"])
                inputs.append(
                    emit(
                        "ara_load",
                        "restore",
                        out,
                        epoch,
                        start - restore,
                        start,
                        i,
                        j,
                        h,
                        w,
                        1,
                        [partial[prev]],
                        group,
                    )
                )
            last = k0 + k == int(case["K"])
            if last or case["strategy"] == "B":
                duration = int(width * assumptions["store_fraction_of_group"])
                idx = emit(
                    "ara_store",
                    "final_store" if last else "spill",
                    out,
                    epoch,
                    end,
                    end + duration,
                    i,
                    j,
                    h,
                    w,
                    1,
                    inputs,
                    group,
                )
                if last:
                    final[block].append(idx)
                else:
                    partial[prev] = idx
        if segment["event_C"] not in ("", None):
            deps = final[block]
            ready = max(result[i]["end_tick"] for i in deps)
            deadline = int(slots[out["allocation_id"]]["release_epoch"]) * t
            emit(
                "dma_out",
                "drain",
                out,
                epoch,
                ready,
                deadline,
                *(int(out[x]) for x in ("row0", "col0", "rows", "cols")),
                1,
                deps,
            )
    return result


def totals(events):
    q = Counter()
    for e in events:
        amount = e["length_B"]
        q[e["action"]] += amount
        q[e["phase"]] += amount
    read = q["ara_load"] + q["dma_out"]
    write = q["dma_in"] + q["ara_store"]
    return dict(
        dma_in_B=q["dma_in"],
        dma_out_B=q["dma_out"],
        dma_B=q["dma_in"] + q["dma_out"],
        ab_load_B=q["compute"],
        partial_read_B=q["restore"],
        partial_write_B=q["spill"],
        final_write_B=q["final_store"],
        ara_load_B=q["ara_load"],
        ara_store_B=q["ara_store"],
        spm_read_B=read,
        spm_write_B=write,
        spm_total_B=read + write,
    )


def rates(q, budget):
    return {
        f"{k}_per_cycle": q[k] / budget
        for k in ("dma_B", "spm_read_B", "spm_write_B", "spm_total_B")
    }


def intervals(events, ara_B, dma_B):
    """Sweep interval boundaries under uniform demand, never expanding clock cycles."""
    changes = defaultdict(Counter)
    for e in events:
        start, end = e["start_tick"], e["end_tick"]
        rate = Fraction(e["length_B"], end - start)
        changes[start][e["action"]] += rate
        changes[end][e["action"]] -= rate
    demand = Counter()
    bounds = sorted(changes)
    timeline = []
    for lo, hi in zip(bounds, bounds[1:]):
        demand.update(changes[lo])
        active = [a for a in ACTIONS if demand[a] > 0]
        if not active:
            continue
        # Co-ready class envelope: one offered beat per active class.
        offered = Counter()
        sources = {}
        for a in active:
            source, direction = ACTIONS[a]
            offered[direction] += ara_B if source == "Ara" else dma_B
            sources[source] = ara_B if source == "Ara" else dma_B
        r = demand["ara_load"] + demand["dma_out"]
        w = demand["dma_in"] + demand["ara_store"]
        timeline.append(
            dict(
                start_tick=lo,
                end_tick=hi,
                active="|".join(active),
                **{f"{a}_B_per_tick": float(demand[a]) for a in ACTIONS},
                read_B_per_tick=float(r),
                write_B_per_tick=float(w),
                total_B_per_tick=float(r + w),
                ara_rw_B_per_tick=float(demand["ara_load"] + demand["ara_store"]),
                offered_read_B=offered["R"],
                offered_write_B=offered["W"],
                offered_total_B=sum(offered.values()),
                one_per_source_B=sum(sources.values()),
            )
        )
    return timeline


def maxima(timeline):
    # Read, write and sum may peak in different intervals.
    keys = (
        "read_B_per_tick",
        "write_B_per_tick",
        "total_B_per_tick",
        "ara_load_B_per_tick",
        "ara_store_B_per_tick",
        "ara_rw_B_per_tick",
        "offered_read_B",
        "offered_write_B",
        "offered_total_B",
        "one_per_source_B",
    )
    return {key: max(x[key] for x in timeline) for key in keys}


def logical_requests(plan, assumptions, count=1):
    """Generate typed rectangle requests before any port or bank arbitration."""
    from dataclasses import replace
    from models import dma
    from models.working_set import working_set

    t = plan.tile
    moves, segments = dma.generate(replace(plan, tile=replace(t, N=count * t.N)))
    buffers, _ = working_set(moves)
    case = dict(
        TE=t.TE, K=t.K, strategy=plan.strategy, input_B=plan.input_B, output_B=plan.output_B
    )
    events = windows(segments, moves, buffers, case, "reuse", assumptions)
    if totals(events)["dma_B"] != dma.totals(moves)["dma_B"]:
        raise ArithmeticError("DMA volume mismatch")
    return events, len(segments) // count


def peak_window_rates(events):
    """Sweep half-open requests and return independent peak payloads per logical tick."""
    changes = defaultdict(Counter)
    for e in events:
        left, right = e["start_tick"], e["end_tick"]
        per_tick = e["length_B"] / (right - left)
        changes[left][e["source"]] += per_tick
        changes[right][e["source"]] -= per_tick
    live = Counter()
    high = Counter()
    for t in sorted(changes):
        live.update(changes[t])
        for key in ("DMA", "Ara"):
            high[key] = max(high[key], live[key])
        high["SPM"] = max(high["SPM"], sum(live.values()))
    return high
