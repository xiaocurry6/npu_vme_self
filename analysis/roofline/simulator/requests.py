"""Logical row requests for the resident 2 x 2 FP16 tile group."""
from dataclasses import dataclass
from math import ceil
from models.array import analyze
from models.tiling import Tiling


@dataclass(frozen=True)
class Segment:
    block: int
    index: int
    epoch: int
    m: int
    n: int
    k: int
    last: bool


def segments(layer, kb, mb=64, nb=64):
    m, n, k = layer
    epoch = block = 0
    for i in range(0, m, mb):
        for j in range(0, n, nb):
            for p in range(0, k, kb):
                yield Segment(
                    block,
                    p // kb,
                    epoch,
                    min(mb, m - i),
                    min(nb, n - j),
                    min(kb, k - p),
                    p + kb >= k,
                )
                epoch += 1
            block += 1


def buffer_names(seg, copies):
    return tuple(
        t + str((seg.block if t == "C" else seg.epoch) % int(c)) for t, c in zip("ABC", copies)
    )


def rectangle(slot, start, rows, width, beat, group=-1):
    if min(start,rows,width)<0 or beat<=0 or start + rows > slot.rows or width > slot.row_B:
        raise ValueError("rectangle overrun")
    for i in range(start, start + rows):
        for j in range(0, width, beat):
            offset = i * slot.stride_B + j
            parts = tuple(
                (slot.base_B + offset + delta, b, r, l, size)
                for delta, (b, r, l, size) in fragments(slot, offset, min(beat, width - j))
            )
            if any(r>=slot.depth_words for _,b,r,l,z in parts):
                raise ValueError("bank depth exceeded")
            yield group, slot.slot, parts


def fragments(slot, offset, size):
    pos = 0
    for frag in slot.split(offset, size):
        yield pos, frag
        pos += frag[-1]


def inputs(slots, names, m, n, k, beat):
    reads = []
    work = []
    for i in range(0, k, 2):
        tk = min(2, k - i)
        for name, width in zip(names, (2 * m, 2 * n)):
            reads.extend(rectangle(slots[name], i, tk, width, beat, len(work)))
        work.append(analyze(Tiling(m, n, tk, m, n, tk, 32, 2, 4096), 8, 2)[0].cycles)
    return reads, work


def drain_partition(rows, kb, K, index):
    # Release the old C by the next output boundary. Assign whole rows by K progress.
    return rows * (index * kb) // K, rows * min((index + 1) * kb, K) // K


class Ownership:
    def __init__(self):
        self.live = {}

    def claim(self, names, tag):
        if any(x in self.live for x in names):
            raise ValueError("premature overwrite")
        for x in names:
            self.live[x] = tag

    def check(self, names, tag):
        if any(self.live.get(x) != tag for x in names):
            raise ValueError("stale buffer")

    def release(self, names, tag):
        self.check(names, tag)
        for x in names:
            del self.live[x]


def resident_inputs(slots, names, m, n, k, beat, te, kmax, d, pk):
    """Load each locally retained operand slice once, then issue all its tile instructions."""
    if ceil(m / te) * ceil(n / te) > 4 or pk > kmax:
        raise ValueError("not a resident group")
    reads, work = [], []
    size = 4 // kmax
    for i in range(0, k, kmax):
        tk = min(kmax, k - i)
        for name, width in zip(names, (m, n)):
            reads.extend(rectangle(slots[name], i, tk, width * size, beat, len(work)))
        work.append(analyze(Tiling(m, n, tk, m, n, tk, te, kmax, 4096), d, pk)[0].cycles)
    return reads, work


def quota(t, pct):
    """At most one opportunity per cycle. Keep fractional phase across barriers."""
    if not 0 < pct <= 100 or type(pct) != int:
        raise ValueError("integer percentage required")
    return (t + 1) * pct // 100 - t * pct // 100
