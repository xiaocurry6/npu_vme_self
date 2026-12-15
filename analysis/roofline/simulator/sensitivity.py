"""Step 09 shape-specific requests and a fractional DMA issue budget."""
from collections import Counter
from functools import lru_cache
from math import ceil
from models.array import instruction
from simulator.requests import segments, rectangle, buffer_names, drain_partition, Ownership
from simulator.engine import stage
from simulator.banks import Banks, Word


def quota(t, bw):
    return (t + 1) * bw // 16 - t * bw // 16


def variable_stage(streams, work, port, mode, a):
    """Adapt step 08 issue for fractional and multi-beat rates, without trace storage."""
    bank = Banks(port, a["queue_words_per_flow"], False, a["read_latency"])
    left = Counter(g for g, _, parts in streams[0] for _ in parts if g >= 0)
    pos = [0] * 3
    pending = [sum(len(x[2]) for x in stream) for stream in streams]
    stats = Counter()
    done = t = busy = 0
    turn = 1

    def issue(f):
        nonlocal turn
        if pos[f] >= len(streams[f]):
            return False
        group, name, parts = streams[f][pos[f]]
        if group >= done + a["input_slice_buffers"]:
            return False
        if not bank.room(f, len(parts)):
            stats["queue_hold"] += 1
            return False
        direction = "W" if f == 1 or (not f and not work) else "R"
        for _, b, r, _, size in parts:
            bank.issue(Word(stats["words"], f, direction, b, r, t, group))
            stats["words"] += 1
            stats[direction] += size
        pos[f] += 1
        if f:
            turn = 3 - f
        return True

    while True:
        for w in bank.complete(t):
            pending[w.flow] -= 1
            if w.group >= 0:
                left[w.group] -= 1
        if busy and busy == t:
            done += 1
            busy = 0
        if not busy and done < len(work):
            if left[done]:
                stats["input_wait"] += 1
            else:
                busy = t + work[done]
        if done == len(work) and not any(pending):
            break
        if t > 1000000:
            raise ArithmeticError("no progress")
        issue(0)
        for _ in range(quota(t, a["dma_B_per_cycle"])):
            order = (turn, 3 - turn) if mode == "concurrent" else ((1,) if pending[1] else (2,))
            if not any(issue(f) for f in order):
                break
        bank.grant(t)
        t += 1
    if bank.returns or bank.dependencies or bank.queues:
        raise ArithmeticError("unfinished")
    stats.update(
        compute=sum(work), cycles=t, conflicts=bank.waited, port_lb=max(bank.offered.values())
    )
    return stats


def simulate(layer, kb, slots, s, d, pk, options, port="1RW", variable=False):
    """One resident output block per iteration, two A/B and C slots."""
    a = dict(
        queue_words_per_flow=options["depth"],
        read_latency=options["latency"],
        beat_B=16,
        dma_B_per_cycle=options["dma"],
        input_slice_buffers=2,
    )
    stats = Counter()

    @lru_cache(None)
    def run(load=None, pre=None, out=None, store=None):
        ara = []
        work = []
        incoming = []
        drain = []
        if load:
            names, m, n, k = load
            for i in range(0, k, 4 // s):
                tk = min(k - i, 4 // s)
                for name, width in zip(names, (m, n)):
                    ara.extend(rectangle(slots[name], i, tk, width * s, 16, len(work)))
                work.append(
                    sum(
                        instruction((min(m - y, 32), min(n - x, 32), tk), d, pk).cycles
                        for y in range(0, m, 32)
                        for x in range(0, n, 32)
                    )
                )
        if pre:
            names, m, n, k = pre
            for name, width in zip(names, (m, n)):
                incoming.extend(rectangle(slots[name], 0, k, width * s, 16))
        if out:
            name, lo, hi, n = out
            drain = list(rectangle(slots[name], lo, hi - lo, n * 4, 16))
        if store:
            name, m, n = store
            ara = list(rectangle(slots[name], 0, m, n * 4, 16))
        streams = [ara, incoming, drain]
        if variable or options["dma"] not in (8, 16):
            result = variable_stage(streams, work, port, options["mode"], a)
        else:
            result = stage(streams, work, port, options["mode"], False, a)[0]
        result["short_beats"] = sum(
            sum(p[-1] for p in parts) < 16 for stream in streams for _, _, parts in stream
        )
        return result

    seq = list(segments(layer, kb))

    def ab(z):
        return buffer_names(z, "222")[:2], z.m, z.n, z.k

    owner = Ownership()
    owner.claim(ab(seq[0])[0], 0)
    stats.update(run(pre=ab(seq[0])))
    old = None
    for i, z in enumerate(seq):
        owner.check(ab(z)[0], i)
        pre = ab(seq[i + 1]) if i + 1 < len(seq) else None
        if pre:
            owner.claim(pre[0], i + 1)
        out = None
        if old:
            owner.check([old], z.block - 1)
            lo, hi = drain_partition(height, kb, layer[2], z.index)
            if hi > lo:
                out = old, lo, hi, width
        stats.update(run(ab(z), pre, out))
        owner.release(ab(z)[0], i)
        if z.last:
            if old:
                owner.release([old], z.block - 1)
            old = buffer_names(z, "222")[2]
            height, width = z.m, z.n
            owner.claim([old], z.block)
            stats.update(run(store=(old, height, width)))
    stats.update(run(out=(old, 0, height, width)))
    owner.release([old], seq[-1].block)
    if owner.live:
        raise ArithmeticError("unreleased")
    return stats
