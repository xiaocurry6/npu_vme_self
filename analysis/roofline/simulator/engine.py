"""Cycle engine. Memoize identical stages only at empty-queue barriers."""
from collections import Counter

from simulator.banks import Banks, Word, Reassembly
from simulator.requests import resident_inputs, quota
from math import gcd, lcm
from simulator.requests import segments, buffer_names, inputs, rectangle, drain_partition, Ownership

FLOW = ("ara", "dma_in", "dma_out")


def stage(streams, work, port, mode, ideal, a, trace=0):
    bank = Banks(port, a["queue_words_per_flow"], ideal, a["read_latency"])
    wide = "dma_beat_B" in a
    phase = a.get("phase", 0)
    assembly = Reassembly()
    pos = [0] * 3
    left = Counter(g for g, _, parts in streams[0] for _ in parts if g >= 0)
    result = Counter()
    records = []
    qwait = [0] * 3
    ready = [None] * 3
    done = 0
    compute_end = None
    t = 0
    turn = 1
    remaining = [sum(len(parts) for _, _, parts in stream) for stream in streams]
    rate = 1 if wide else a["beat_B"] // a["dma_B_per_cycle"]
    if max((len(x[2]) for stream in streams for x in stream), default=0) > bank.depth:
        raise ValueError("beat cannot enter queue")
    result["source_lb"] = max(len(streams[0]), (len(streams[1]) + len(streams[2])) * rate)
    if wide:
        result["source_lb"] = max(
            len(streams[0]) * 100 // a["vlsu_pct"],
            (len(streams[1]) + len(streams[2])) * 100 // a["dma_pct"],
        )
    while True:
        for w in bank.complete(t):
            if wide:
                assembly.arrive(w.tag, w.index, w.payload, t, w.record)
            remaining[w.flow] -= 1
            if w.group >= 0:
                left[w.group] -= 1
        if compute_end == t:
            done += 1
            compute_end = None
        if done < len(work) and compute_end is None:
            if not left[done]:
                compute_end = t + work[done]
                result["compute"] += work[done]
            else:
                result["input_wait"] += 1
        if not any(remaining) and done == len(work):
            break
        if done == len(work) and work:
            result["prefetch_drain_tail"] += 1
        if t > 1000000:
            raise RuntimeError("stage deadlock")
        # One Ara beat per cycle. DMA shares a single sustained byte budget.
        dma = [turn, 3 - turn] if mode == "concurrent" else ([1] if remaining[1] else [2])
        if wide:
            # Freeze the logical merge order even if one DMA queue stalls.
            dma = [next((f for f in dma if pos[f] < len(streams[f])), turn)]
        sent = False
        for f in [0, *dma]:
            if pos[f] >= len(streams[f]):
                continue
            group, name, parts = streams[f][pos[f]]
            if group >= done + a["input_slice_buffers"]:
                result["slice_hold"] += 1
                continue
            if ready[f] is None:
                ready[f] = t
            if wide and not quota(phase + t, a["dma_pct" if f else "vlsu_pct"]):
                result["source_hold"] += 1
                continue
            if f and ((t + 1) % rate or sent):
                result["source_hold"] += 1
                continue
            if not bank.room(f, len(parts)):
                result["queue_hold"] += 1
                qwait[f] += 1
                continue
            if f:
                turn = 3 - f
                sent = True
            direction = "W" if f == 1 or (f == 0 and not work) else "R"
            if wide:
                tag = result["beats"]
                assembly.begin(tag, parts)
                result["beats"] += 1
                width = a["dma_beat_B"] if f else 16
                result["split_beats"] += int(len(parts) > 1)
                result["unaligned"] += int(parts[0][0] % width != 0)
                result["short_beats"] += int(sum(p[-1] for p in parts) < width)
            for index, (addr, b, row, l, size) in enumerate(parts):
                uid = result["words"]
                rec = None
                if trace and (t < trace or pos[f] == len(streams[f]) - 1):
                    rec = dict(
                        cycle=t,
                        request_id=uid,
                        source="DMA" if f else "Ara",
                        flow=FLOW[f],
                        direction=direction,
                        slot=name,
                        address_B=addr,
                        length_B=size,
                        bank=b,
                        bank_row=row,
                        byte_lane=l,
                        ready=ready[f],
                        issue=t,
                        grant=None,
                        complete=None,
                        issue_wait="queue" if qwait[f] else "source" if ready[f] < t else "none",
                        wait_reason="none",
                    )
                    records.append(rec)
                word = Word(uid, f, direction, b, row, t, group, record=rec)
                if wide:
                    word.tag, word.index = tag, index
                    word.payload = bytes(size)
                    result["partial_writes"] += int(direction == "W" and size < a["word_B"])
                    if rec is not None:
                        rec.update(
                            beat_id=tag,
                            part=index,
                            byte_offset=addr - parts[0][0],
                            beat_complete=None,
                        )
                bank.issue(word)
                result["words"] += 1
                result[direction] += size
                result[FLOW[f] + "_B"] += size
            ready[f] = None
            qwait[f] = 0
            pos[f] += 1
        bank.grant(t)
        t += 1
    if wide and (
        assembly.pending
        or any(bank.pending.values())
        or assembly.completed != result["beats"]
        or assembly.bytes != result["R"] + result["W"]
    ):
        raise ArithmeticError("beat conservation")
    if (
        bank.dependencies
        or bank.queues
        or bank.returns
        or sum(bank.used.values()) != result["words"]
    ):
        raise ArithmeticError("uncompleted request")
    result.update(
        cycles=t,
        conflicts=bank.waited,
        word_wait=bank.wait_cycles,
        port_lb=max(bank.offered.values(), default=0),
    )
    for (b, d), v in bank.used.items():
        result[f"bank{b}{d}"] = v
    return result, records


def simulate(slots, row, layer, cfg, mode, ideal, trace=False):
    a = cfg["assumptions"]
    beat = a["beat_B"]
    copies = row["copies"]
    kb = int(row["K_b"])
    wide = "dma_beat_B" in a
    dma_beat = a.get("dma_beat_B", beat)
    size = 4 // int(row.get("KMAX", 2)) if wide else 2
    peak = int(row["D"]) ** 2 * int(row["P_K"]) if wide else 128
    period = lcm(*(100 // gcd(100, a[k]) for k in ("vlsu_pct", "dma_pct"))) if wide else 1
    seq = list(segments(layer, kb, int(row.get("M_b", 64)), int(row.get("N_b", 64))))
    owner = Ownership()
    cache = {}
    stats = Counter()
    logs = []
    timeline = []
    budget = 0
    last = None

    def run(kind, seg, load=None, prefetch=None, drain=None, store=None):
        nonlocal budget
        phase = stats["cycles"] % period
        key = (load, prefetch, drain, store, phase)
        if key not in cache:
            ara = []
            work = []
            pre = []
            out = []
            if load:
                if wide:
                    ara, work = resident_inputs(
                        slots, *load, beat, *(int(row[k]) for k in ("TE", "KMAX", "D", "P_K"))
                    )
                else:
                    ara, work = inputs(slots, *load, beat)
            if prefetch:
                names, m, n, k = prefetch
                for slot, width in zip(names, (m, n)):
                    pre.extend(rectangle(slots[slot], 0, k, size * width, dma_beat))
            if drain:
                name, start, stop, n = drain
                out = list(rectangle(slots[name], start, stop - start, n * 4, dma_beat))
            if store:
                name, m, n = store
                ara = list(rectangle(slots[name], 0, m, n * 4, beat))
            cache[key] = stage(
                [ara, pre, out],
                work,
                row["port"],
                mode,
                ideal,
                dict(a, phase=phase),
                cfg["trace"]["cycles_per_stage"] if trace else 0,
            )
        elapsed, sample = cache[key]
        start = stats["cycles"]
        if load:
            budget += seg.m * seg.n * seg.k * 5 / (4 * peak)
        if trace and (seg.block < 2 or kind == "drain"):
            tag = dict(block=seg.block, epoch=seg.epoch, phase=kind)
            timeline.append(
                dict(
                    **tag,
                    start=start,
                    end=start + elapsed["cycles"],
                    compute=elapsed["compute"],
                    wait=elapsed["input_wait"],
                    tail=elapsed["prefetch_drain_tail"],
                )
            )
            if seg.index in (0, 1) or seg.last or not load:
                for x in sample:
                    y = dict(x)
                    for k in ("cycle", "ready", "issue", "grant", "complete"):
                        y[k] += start
                    if wide:
                        y["beat_id"] += stats["beats"]
                        y["beat_complete"] += start
                    y["request_id"] += stats["words"]
                    logs.append(dict(**tag, **y, deadline=budget))
        stats.update(elapsed)
        stats[kind + "_cycles"] += elapsed["cycles"]
        if load:
            late = max(0, stats["cycles"] - budget)
            stats["misses"] += int(late > 1e-8)
            stats["max_late"] = max(stats["max_late"], late)
            if seg.block == 1:
                stats["steady"] += elapsed["cycles"]
        if store and seg.block == 1:
            stats["steady"] += elapsed["cycles"]

    def ab(seg):
        return (buffer_names(seg, copies)[:2], seg.m, seg.n, seg.k)

    for i, s in enumerate(seq):
        names = buffer_names(s, copies)
        if i == 0 or copies[0] == "1":
            owner.claim(names[:2], i)
            run("startup" if not i else "single_load", s, prefetch=ab(s))
        owner.check(names[:2], i)
        pre = None
        if copies[0] == "2" and i + 1 < len(seq):
            pre = ab(seq[i + 1])
            owner.claim(pre[0], i + 1)
        out = None
        if last:
            slot = buffer_names(last, copies)[2]
            owner.check([slot], last.block)
            lo, hi = drain_partition(last.m, kb, layer[2], s.index)
            if hi > lo:
                out = (slot, lo, hi, last.n)
        run("segment", s, load=ab(s), prefetch=pre, drain=out)
        owner.release(names[:2], i)
        if s.last:
            if last:
                owner.release([slot], last.block)
            owner.claim([names[2]], s.block)
            run("store", s, store=(names[2], s.m, s.n))
            last = s
    run("drain", last, drain=(names[2], 0, last.m, last.n))
    owner.release([names[2]], last.block)
    if owner.live:
        raise ArithmeticError("live final buffers")
    return stats, logs, timeline


def axi_phases(row, slots):
    """Step 14 uses step 13 ownership barriers and instruction groups for resident 222."""
    if row["strategy"] != "A" or row["copies"] != "222":
        raise ValueError("expected resident double buffers")
    layer = tuple(int(row[k]) for k in "MNK")
    kb = int(row["K_b"])
    seq = list(segments(layer, kb, int(row["M_b"]), int(row["N_b"])))
    owner = Ownership()

    def ab(s):
        return buffer_names(s, "222")[:2], s.m, s.n, s.k

    owner.claim(ab(seq[0])[0], 0)
    yield "startup", None, ab(seq[0]), None, None, 0
    last = None
    for i, s in enumerate(seq):
        owner.check(ab(s)[0], i)
        pre = None
        if i + 1 < len(seq):
            pre = ab(seq[i + 1])
            owner.claim(pre[0], i + 1)
        out = None
        if last:
            slot = buffer_names(last, "222")[2]
            owner.check([slot], last.block)
            lo, hi = drain_partition(last.m, kb, layer[2], s.index)
            if hi > lo:
                out = (slot, lo, hi, last.n)
        yield "segment", ab(s), pre, out, None, s.m * s.n * s.k
        owner.release(ab(s)[0], i)
        if s.last:
            if last:
                owner.release([slot], last.block)
            name = buffer_names(s, "222")[2]
            owner.claim([name], s.block)
            yield "store", None, None, None, (name, s.m, s.n), 0
            last = s
    yield "drain", None, None, (name, 0, last.m, last.n), None, 0
    owner.release([name], last.block)
    if owner.live:
        raise ArithmeticError("unreleased")


def fabric_run(cfg, row, slots, scenario, trace=False, host_offsets=None):
    """Replay identical closed phases only after every transaction has retired."""
    from simulator.axi import Pipeline

    phases = (
        axi_phases(row, slots) if scenario == "gemm" else [(scenario, None, None, None, None, 0)]
    )
    cache = {}
    counts = Counter()
    stats = Counter()
    hist = Counter()
    log = []
    progress = elapsed = 0
    target = int(row["D"]) ** 2 * int(row["P_K"]) * 0.8
    pre_index, last_block = 0, -1
    for phase in phases:
        kind, load, pre, out, store, mac = phase
        offsets = (
            host_offsets(pre_index if pre else None, last_block if out else None)
            if host_offsets
            else (0, 0, 0)
        )
        pre_index += int(bool(pre))
        last_block += int(bool(store))
        key = (phase, offsets)
        if key not in cache:
            sample = trace and not log and (scenario != "gemm" or load and pre and out)
            s, h, local = Pipeline(dict(cfg, host_offsets=offsets), row, slots, phase, sample).run()
            if sample:
                log = [dict(x, cycle=x["cycle"] + elapsed, phase=kind) for x in local]
            cache[key] = s, h
        s, h = cache[key]
        counts[key] += 1
        elapsed += s["cycles"]
        if load:
            progress += mac
            late = max(0, elapsed - progress / target)
            stats["misses"] += int(late > 0)
            stats["max_late"] = max(stats["max_late"], late)
    for phase, (s, h) in cache.items():
        mult = counts[phase]
        for k, v in s.items():
            if k in ("arb_max", "cpu_max_wait", "vlsu_max_wait"):
                stats[k] = max(stats[k], v)
            else:
                stats[k] += v * mult
        for latency, num in h.items():
            hist[latency] += num * mult
    if stats["cycles"] != elapsed:
        raise ArithmeticError("clock")
    if scenario == "gemm":
        if (
            progress != int(row["M"]) * int(row["N"]) * int(row["K"])
            or stats["payload_dma"] != int(row["R"])
            or stats["payload_vlsu"] != int(row["ara_B"])
            or stats["compute"] != int(row["compute"])
        ):
            raise ArithmeticError("phase accounting")
    return stats, hist, log
