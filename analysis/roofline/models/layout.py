"""Static word placement, physical footprints and concurrent demand. No cycle simulation."""
from collections import Counter, defaultdict
from dataclasses import dataclass, asdict
from functools import lru_cache
from itertools import combinations


def applicable(policy, n, copies):
    if policy == "striped":
        return True
    if policy == "separate_c":
        return n >= 2
    if policy in ("pingpong", "grouped"):
        return n >= 2 and copies[0] == 2
    raise ValueError(policy)


@dataclass(frozen=True)
class Slot:
    slot: str
    first_bank: int
    group_banks: int
    depth_words: int
    word_B: int
    mapping: str
    local_base_B: int
    rows: int
    row_B: int
    stride_B: int
    gap_B: int

    @classmethod
    def from_record(cls, record):
        """Read a 07_slots row. Only use placements that passed the capacity check."""
        return cls(
            **{
                k: record[k] if k in ("slot", "mapping") else int(record[k])
                for k in cls.__annotations__
            }
        )

    @property
    def base_B(self):
        return self.first_bank * self.depth_words * self.word_B + self.local_base_B

    @property
    def size_B(self):
        return self.rows * self.stride_B

    def address(self, offset):
        """Decode a byte within the slot, including padding. Never wrap overflow into valid rows."""
        if not 0 <= offset < self.size_B:
            raise ValueError("outside slot")
        q, lane = divmod(self.local_base_B + offset, self.word_B)
        if self.mapping == "stripe":
            row, bank = divmod(q, self.group_banks)
        elif self.mapping == "linear":
            page, inner = divmod(q, self.depth_words)
            bank = page % self.group_banks
            row = (page // self.group_banks) * self.depth_words + inner
        else:
            raise ValueError(self.mapping)
        return self.first_bank + bank, row, lane

    def split(self, offset, length):
        if length <= 0 or offset < 0 or offset + length > self.size_B:
            raise ValueError("invalid request")
        while length:
            bank, row, lane = self.address(offset)
            size = min(length, self.word_B - lane)
            yield bank, row, lane, size
            offset += size
            length -= size

    def prefix(self, end_B, b):
        """Number of words on bank b before a group-relative word boundary."""
        if end_B % self.word_B:
            raise ValueError("not a word boundary")
        index = b - self.first_bank
        if not 0 <= index < self.group_banks:
            return 0
        chunk = self.depth_words if self.mapping == "linear" else 1
        pages, remainder = divmod(end_B // self.word_B, chunk * self.group_banks)
        return pages * chunk + min(chunk, max(0, remainder - index * chunk))

    def export(self):
        bank, row, _ = self.address(0)
        return dict(
            **asdict(self),
            base_B=self.base_B,
            base_bank=bank,
            base_row=row,
            size_B=self.size_B,
            pad_B=self.rows * (self.stride_B - self.row_B),
        )


def place(shapes, n, depth, w, policy, variant, order):
    """Use disjoint group address spaces. Move the B bundle after A and C."""
    if n < 1 or (policy != "striped" and (n < 2 or n % 2)):
        raise ValueError("unequal groups")
    if sorted(order) != list("ABC"):
        raise ValueError(order)
    slots = {}
    ends = Counter()
    shifted = set()
    for name in sorted(shapes, key=lambda s: (order.index(s[0]), s[1])):
        rows, width = shapes[name]
        if policy == "striped":
            first, g = 0, n
        elif policy == "separate_c":
            first, g = int(name[0] == "C") * (n // 2), n // 2
        elif policy in ("pingpong", "grouped"):
            first, g = int(name[1]) * (n // 2), n // 2
        else:
            raise ValueError(policy)
        gap = 0
        if name[0] == "B" and first not in shifted:
            shifted.add(first)
            gap = variant["shift_B_words"] * w
        stride = ((width + w - 1) // w + variant["pad_words"]) * w
        s = Slot(
            name,
            first,
            g,
            depth,
            w,
            "linear" if policy == "pingpong" else "stripe",
            ends[first] + gap,
            rows,
            width,
            stride,
            gap,
        )
        slots[name] = s
        ends[first] = s.local_base_B + s.size_B
    return slots


def lives(buffers):
    """Unique live sets retain their first occurrence, including simultaneous release/allocation."""
    changes = defaultdict(list)
    shapes = {}
    prior = {}
    for r in buffers:
        slot = r["slot"]
        dims = (r["rows"], r["row_stride_B"])
        if shapes.setdefault(slot, dims) != dims or dims[0] * dims[1] != r["slot_B"]:
            raise ValueError("step 07 requires regular slot shapes")
        lo, hi = r["alloc_epoch"], r["release_epoch"]
        if lo >= hi or prior.get(slot, -1) > lo:
            raise ValueError("overlapping users of " + slot)
        prior[slot] = hi
        changes[lo].append((1, slot))
        changes[hi].append((-1, slot))
    active = set()
    states = {}
    for epoch in sorted(changes):
        for change, slot in sorted(changes[epoch]):
            if change < 0:
                active.remove(slot)
            else:
                active.add(slot)
        states.setdefault(tuple(sorted(active)), epoch)
    if active:
        raise ArithmeticError("unreleased buffers")
    return shapes, states


def footprints(slots, states, n):
    """Check every physical row extent, including unused address gaps and final-row padding."""
    banks = []
    for b in range(n):
        spans = {}
        pad = gap = 0
        for name, s in slots.items():
            start = s.prefix(s.local_base_B, b)
            end = s.prefix(s.local_base_B + s.size_B, b)
            gap += start - s.prefix(s.local_base_B - s.gap_B, b)
            if start == end:
                continue
            spans[name] = (start, end)
            if s.stride_B > s.row_B:
                if s.row_B % s.word_B:
                    raise ValueError("unaligned input shape")
                for i in range(s.rows):
                    pos = s.local_base_B + i * s.stride_B
                    pad += s.prefix(pos + s.stride_B, b) - s.prefix(pos + s.row_B, b)
        # Addresses of distinct slots are disjoint even if never used together.
        prev = 0
        for lo, hi in sorted(spans.values()):
            if lo < prev:
                raise ArithmeticError("physical alias")
            prev = hi
        w = next(iter(slots.values())).word_B
        depth = next(iter(slots.values())).depth_words
        peak, epoch = max(
            (sum(hi - lo for k, (lo, hi) in spans.items() if k in live), -t)
            for live, t in states.items()
        )
        reserved = sum(hi - lo for lo, hi in spans.values())
        if reserved + gap != prev:
            raise ArithmeticError("lost allocation")
        banks.append(
            dict(
                bank=b,
                slots="|".join(spans),
                reserved_B=reserved * w,
                padding_B=pad * w,
                gap_B=gap * w,
                live_peak_B=peak * w,
                peak_epoch=-epoch,
                high_water_B=prev * w,
                depth_words=depth,
                free_B=(depth - prev) * w,
                overflow_B=max(0, prev - depth) * w,
            )
        )
    return banks


@lru_cache(maxsize=16384)
def distribution(s, n, offset, rows, width, repeat, beat):
    """Per-bank fragment counts for one compact rectangular transfer after changing pitch."""
    y, col = divmod(offset, s.row_B)
    if y + rows > s.rows or col + width > s.row_B:
        raise ValueError("invalid rectangle")
    w = s.word_B
    # All FP16 rectangles have integral rows of complete requests and SRAM words.
    if col % w or width % w or width % beat or max(beat, w) % min(beat, w):
        raise ValueError("nonintegral request grid")
    words = [0] * n
    for i in range(y, y + rows):
        lo = s.local_base_B + i * s.stride_B + col
        for b in range(s.first_bank, s.first_bank + s.group_banks):
            words[b] += s.prefix(lo + width, b) - s.prefix(lo, b)
    fragments = [v * repeat * max(1, w // beat) for v in words]
    if sum(fragments) * min(w, beat) != rows * width * repeat:
        raise ArithmeticError("byte mismatch")
    return tuple(fragments)


def analyze_access(slots, events, n, beat, port):
    """Sweep event boundaries. No arbitration, request issue order or stalls."""
    w = next(iter(slots.values())).word_B
    changes = defaultdict(list)
    loads = [Counter() for _ in range(n)]
    for idx, e in enumerate(events):
        name = e["slot"]
        start, end = e["start_tick"], e["end_tick"]
        counts = distribution(
            slots[name], n, e["offset_B"], e["rows"], e["row_B"], e["repeat"], beat
        )
        for bank, x in enumerate(counts):
            loads[bank][e["direction"]] += x
        label = e["action"] + "." + name
        changes[start].append((1, idx, label, counts, end - start))
        changes[end].append((-1, idx, label, counts, end - start))
    times = sorted(changes)
    active = {}
    stats = [
        dict(
            peak_ops_per_tick=0.0,
            peak_tick=0,
            peak_actions="",
            contending_ticks=0,
            potential_pairs=set(),
        )
        for _ in range(n)
    ]
    for t, stop in zip(times, times[1:]):
        for change, idx, label, counts, duration in changes[t]:
            if change < 0:
                del active[idx]
            else:
                active[idx] = (label, counts, duration, events[idx]["direction"])
        for b, st in enumerate(stats):
            r = writes = 0
            labels = []
            for label, counts, duration, direction in active.values():
                if not counts[b]:
                    continue
                if direction == "R":
                    r += counts[b] / duration
                else:
                    writes += counts[b] / duration
                labels.append((direction, label))
            pressure = r + writes if port == "1RW" else max(r, writes)
            if pressure > st["peak_ops_per_tick"]:
                st.update(
                    peak_ops_per_tick=pressure,
                    peak_tick=t,
                    peak_actions="|".join(sorted(v for _, v in labels)),
                )
            pairs = {
                "+".join(sorted((x, y)))
                for (d, x), (f, y) in combinations(labels, 2)
                if port == "1RW" or d == f
            }
            if pairs:
                st["potential_pairs"].update(pairs)
                st["contending_ticks"] += stop - t
    for b, st in enumerate(stats):
        st["potential_pairs"] = "|".join(sorted(st["potential_pairs"]))
        read, write = loads[b]["R"], loads[b]["W"]
        st.update(
            read_ops=read,
            write_ops=write,
            partial_writes=write if beat < w else 0,
            cross_word_fragments=read + write if beat > w else 0,
        )
    return stats


def candidate_slots(row, org, policy, variant):
    """Physical A/C/B placement for regular resident blocks, including gaps and row padding."""
    size = 4 // int(row["KMAX"])
    m, n, k = (int(row[f"{x}_b"]) for x in "MNK")
    shapes = {}
    for tensor, c, dims in zip(
        "ABC", row["copies"], [(k, m * size), (k, n * size), (m, 4 * n)]
    ):
        for i in range(int(c)):
            shapes[tensor + str(i)] = dims
    if sum(h * w for h, w in shapes.values()) != int(row["spm_reserved_B"]):
        raise ValueError("logical footprint mismatch")
    options = {"base": (0, 0), "offset": (max(1, 16 // org.word_B), 0), "padded": (0, 1)}
    shift, pad = options[variant]
    slots = place(
        shapes,
        org.banks,
        org.depth_words,
        org.word_B,
        policy,
        dict(shift_B_words=shift, pad_words=pad),
        "ACB",
    )
    banks = footprints(slots, {tuple(slots): 0}, org.banks)
    return slots, banks
