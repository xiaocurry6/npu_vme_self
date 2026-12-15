"""Transaction performance model, with burst buffers at width adapters, not AXI RTL."""
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from random import Random
from math import ceil
from models.interconnect import Fabric
from simulator.arbitration import Arbiter
from simulator.banks import Banks, Word
from simulator.requests import resident_inputs


def bursts(addr, local, length, beat, limit):
    """INCR bursts never cross either endpoint's 4 KiB page."""
    if min(addr, local) < 0 or min(length, beat, limit) <= 0 or limit > 256:
        raise ValueError("burst")
    while length:
        page = min(4096 - addr % 4096, 4096 - local % 4096)
        cap = beat * limit - max(addr % beat, local % beat)
        n = min(page, cap, length)
        yield addr, local, n, n == page and length > n, n < cap
        length -= n
        addr += n
        local += n


def beats(addr, n, w):
    while n:
        k = min(w - addr % w, n)
        yield addr, k
        addr += k
        n -= k


class Credits:
    """Source-prefixed local IDs, independent read and write quotas."""

    def __init__(self):
        self.live = {}

    def acquire(self, src, rw, n, uid):
        for i in range(n):
            key = (src, rw, i)
            if key not in self.live:
                self.live[key] = uid
                return key
        return None

    def retire(self, key, uid):
        if self.live.get(key) != uid:
            raise ArithmeticError("response misroute")
        del self.live[key]


@dataclass
class Tx:
    src: str
    rw: str
    addr: int
    n: int
    slot: object = None
    offset: int = 0
    group: int = -1
    arrival: int = 0
    uid: int = -1
    tag: tuple = None
    pos: int = 0
    pending: int = 0
    phase: int = 0
    local_started: bool = False
    path: tuple = ()


def background(cfg, duration, three=False):
    rng = Random(cfg["seed"])
    traffic = deque()
    if cfg["pressure"]:
        size = cfg["cpu_request_B"]
        for i in range(int(duration * cfg["reference_B"] * cfg["pressure"] / (100 * size))):
            t = i * size * 100 // (cfg["reference_B"] * cfg["pressure"])
            traffic.append(
                Tx(
                    "cpu",
                    "R" if rng.random() < cfg["read_ratio"] else "W",
                    0x4000000 + size * i,
                    size,
                    arrival=t,
                )
            )
    probe = (
        deque(Tx("vlsu", "R", 0x8000000 + i * 64, 64, arrival=i * 8) for i in range(duration // 8))
        if three
        else deque()
    )
    return traffic, probe


def streams(cfg, row, slots, phase):
    kind, load, pre, out, store, mac = phase
    tx = defaultdict(deque)
    work = []
    counters = Counter()
    width = cfg["dma"] // 8
    kmax = int(row.get("KMAX", 2))
    size = 4 // kmax
    offsets = cfg.get("host_offsets", (0, 0, 0))
    host_m, host_n = int(row["M"]), int(row["N"])

    def copy(name, start, rows, n, stride, rw):
        slot = slots[name]
        for i in range(start, start + rows):
            # The selected blocks are page-periodic for host line strides.
            base = offsets["ABC".index(name[0])] + i * stride
            pos = i * slot.stride_B
            for addr, local, length, split, short in bursts(
                base, slot.base_B + pos, n, width, cfg["burst"]
            ):
                tx["in" if rw == "R" else "out"].append(
                    Tx("dma", rw, addr, length, slot, local - slot.base_B)
                )
                counters["page_splits"] += split
                counters["short_bursts"] += short
                counters["dma_bursts"] += 1

    if pre:
        names, m, n, k = pre
        for name, cols in zip(names, (m, n)):
            copy(name, 0, k, cols * size, (host_m if name[0] == "A" else host_n) * size, "R")
    if out:
        name, lo, hi, n = out
        copy(name, lo, hi - lo, 4 * n, host_n * 4, "W")
    if load:
        req, work = resident_inputs(
            slots, *load, 16, int(row["TE"]), kmax, int(row["D"]), int(row["P_K"])
        )
        for g, name, parts in req:
            offset = parts[0][0] - slots[name].base_B
            n = sum(x[-1] for x in parts)
            q = tx["local"]
            # Coalesce adjacent beats within a single row, never across input slices.
            if (
                q
                and q[-1].slot == slots[name]
                and q[-1].group == g
                and offset % slots[name].stride_B
                and q[-1].n < 32
            ):
                q[-1].n += n
            else:
                q.append(Tx("vlsu", "R", 0, n, slots[name], offset, g))
    if store:
        name, m, n = store
        for i in range(m):
            for j in range(0, n * 4, 32):
                tx["local"].append(
                    Tx(
                        "vlsu",
                        "W",
                        0,
                        min(32, n * 4 - j),
                        slots[name],
                        i * slots[name].stride_B + j,
                    )
                )
    duration = sum(work) if load else 0
    if kind in ("cpu", "three", "dma"):
        duration = 4096
        if kind != "cpu":
            for rw, name in [("R", "A0"), ("W", "C0")]:
                for addr, local, n, split, short in bursts(4080, 0, 8190, width, cfg["burst"]):
                    tx["in" if rw == "R" else "out"].append(
                        Tx("dma", rw, addr, n, slots[name], local)
                    )
                    counters["page_splits"] += split
                    counters["short_bursts"] += short
                    counters["dma_bursts"] += 1
    tx["cpu"], tx["probe"] = background(cfg, duration, kind == "three")
    return tx, work, counters


class Pipeline:
    def __init__(self, cfg, row, slots, phase, trace=False):
        self.c = cfg
        self.fabric = Fabric(cfg["topology"], cfg["dma"] // 8, cfg["ddr"] // 8, cfg["controller_B"])
        self.widths = self.fabric.widths
        self.widths["memory"] = self.fabric.ddr
        self.q, self.work, self.stats = streams(cfg, row, slots, phase)
        self.left = Counter(x.group for x in self.q["local"] if x.group >= 0)
        self.bank = Banks("1RW", cfg["spm_queue_words"], ideal=cfg.get("ideal_banks", False))
        self.credits = Credits()
        self.live = 0
        self.buf = 0
        self.nlocal = 0
        self.queues = defaultdict(lambda: defaultdict(deque))
        self.future = defaultdict(list)
        self.arbs = defaultdict(lambda: Arbiter(cfg["policy"], cfg["priority"], cfg["weights"]))
        self.log = []
        self.limit = cfg["trace_limit"] if trace else 0
        self.hist = Counter()
        self.lock = None
        self.direction = None
        self.next_mem = 0
        self.done = 0
        self.end = -1
        self.t = 0

    def record(self, x, event, link, n=0):
        if len(self.log) < self.limit and (
            len(self.log) < self.limit // 3
            or self.c["latency"] <= self.t < self.c["latency"] + 10
            or event in ("RLAST", "B")
            or len(self.queues.get(link, {})) > 1
        ):
            self.log.append(
                dict(
                    cycle=self.t,
                    event=event,
                    channel=link,
                    source=x.src,
                    contenders="|".join(self.queues.get(link, {})),
                    local_id=x.tag[2] if x.tag else "",
                    uid=x.uid,
                    rw=x.rw,
                    valid_B=n,
                )
            )

    def path(self, x):
        fabric = self.fabric
        if x.src == "dma":
            target = "W" if x.rw == "R" else "R"
            a = fabric.route("dma", "DDR", x.rw)
            b = fabric.route("dma", "SPM", target)
            seq = [(k, x.rw) for k in a] + [(k, target) for k in b]
            if x.rw == "W":
                seq = seq[len(a) :] + seq[: len(a)]
        else:
            seq = [(k, x.rw) for k in fabric.route(x.src, "SPM" if x.slot else "DDR", x.rw)]
        return tuple(seq)

    def offer(self, which):
        q = self.q[which]
        if not q or q[0].arrival > self.t:
            return
        x = q[0]
        uid = self.stats["requests"]
        if which == "local":
            if x.group >= self.done + self.c["input_slices"] or self.nlocal >= 8:
                return
            self.nlocal += 1
        else:
            if x.src == "dma" and self.buf + x.n > self.c["fifo_B"]:
                self.stats["fifo_hold"] += 1
                return
            n = self.c["outstanding"] if x.src == "dma" else self.c["cpu_outstanding"]
            tag = self.credits.acquire(x.src, x.rw, n, uid)
            if tag is None:
                self.stats["credit_hold"] += 1
                return
            x.tag = tag
            if x.src == "dma":
                self.buf += x.n
            if x.src == "cpu":
                self.stats["cpu_max_wait"] = max(self.stats["cpu_max_wait"], self.t - x.arrival)
        q.popleft()
        x.uid = uid
        x.path = self.path(x)
        self.live += 1
        self.stats["requests"] += 1
        if x.src == "dma":
            self.stats["dma_" + x.rw + "_bytes"] += x.n
        self.stats["payload_" + x.src] += x.n
        self.record(x, "A" + x.rw, "source", x.n)
        # Address arbitration for accesses to DDR, separate AR and AW channels.
        if which == "local":
            self.enqueue(x)
        else:
            self.queues["A" + x.rw][x.src].append(x)

    def enqueue(self, x):
        if x.phase == len(x.path):
            self.finish(x)
            return
        name, rw = x.path[x.phase]
        if (
            x.slot
            and not x.local_started
            and (x.src == "vlsu" or name in ("local", "private", "spm"))
        ):
            x.local_started = True
            # One local address per request. T3 has distinct DMA and system inputs.
            port = "private" if self.fabric.topology == "T3" and x.src == "dma" else "spm"
            self.queues[port + "_A" + rw][x.src].append(x)
            return
        channel = name if name == "memory" else name + "_" + rw
        self.queues[channel][x.src].append(x)

    def release(self, x):
        self.record(x, "B" if x.rw == "W" else "RLAST", "response")
        self.credits.retire(x.tag, x.uid)
        x.tag = None

    def finish(self, x):
        if x.tag:
            self.release(x)
        self.live -= 1
        self.stats["retired"] += 1
        self.stats["delivered_" + x.src] += x.n
        if x.src == "dma":
            self.buf -= x.n
        elif x.src == "cpu":
            self.hist[self.t - x.arrival] += 1
        elif x.slot:
            self.nlocal -= 1
            if x.group >= 0:
                self.left[x.group] -= 1
        self.record(x, "done", "sink", x.n)

    def advance(self, x, t):
        name, rw = x.path[x.phase]
        x.phase += 1
        x.pos = 0
        if name == "external" and rw == "R":
            self.future[t].append(("release", x))
        if name in ("private", "spm") and rw == "W":
            self.future[t].append((name + "_B", x))
        elif name == "memory" and rw == "W":
            self.future[t + self.c["write_response"]].append(("B", x))
        else:
            self.future[t].append(("next", x))

    def grant(self, ch, queues):
        arb = self.arbs[ch]
        if ch == "memory" and self.t < self.next_mem:
            return
        if ch == "memory" and self.lock is not None:
            source = self.lock
        else:
            source = arb.grant(queues, self.t)
        x = queues[source][0]
        if ch in ("AR", "AW"):
            self.record(x, "address", ch)
            self.future[self.t + (self.c["latency"] if ch == "AR" else 1)].append(("next", x))
            self.stats["busy_" + ch] += 1
        elif ch.endswith(("_AR", "_AW")):
            self.record(x, "address", ch)
            self.future[self.t + 1].append(("next", x))
            self.stats["busy_" + ch] += 1
        elif ch.endswith("_B"):
            self.record(x, "local_B", ch)
            self.finish(x)
            self.stats["busy_" + ch] += 1
        elif ch == "B":
            self.finish(x)
            self.stats["busy_B"] += 1
        else:
            name, rw = x.path[x.phase]
            if name == "memory":
                self.lock = source
                if self.direction and self.direction != rw:
                    self.stats["turns"] += 1
                    self.direction = rw
                    self.next_mem = self.t + self.c["turnaround"]
                    if self.next_mem > self.t:
                        return
                self.direction = rw
            w = self.widths[name]
            base = (
                x.slot.base_B + x.offset
                if name in ("spm", "private", "local") or (x.src == "vlsu" and x.slot)
                else x.addr
            )
            size = min(w - (base + x.pos) % w, x.n - x.pos)
            if name in ("spm", "private"):
                parts = list(x.slot.split(x.offset + x.pos, size))
                flow = 0 if source == "vlsu" else 1 if rw == "W" else 2
                if not self.bank.room(flow, len(parts)):
                    self.stats["bank_hold"] += 1
                    return
                for b, r, l, z in parts:
                    if r >= x.slot.depth_words:
                        raise ArithmeticError("bank overflow")
                    word = Word(self.stats["words"], flow, rw, b, r, self.t)
                    word.tx = x
                    self.bank.issue(word)
                    x.pending += 1
                    self.stats["words"] += 1
            if name == "memory":
                self.next_mem = self.t + ceil(w / self.fabric.controller)
                self.stats["ddr_" + source] += size
            self.record(x, "beat", ch, size)
            self.stats["busy_" + ch] += 1
            self.stats["bytes_" + ch] += size
            self.stats["wire_" + ch] += w
            if source == "dma":
                self.stats["dma_" + name] += size
            x.pos += size
            if x.pos < x.n:
                return
            if name == "memory":
                self.lock = None
            if not x.pending:
                self.advance(x, self.next_mem if name == "memory" else self.t + 1)
        queues[source].popleft()
        if not queues[source]:
            del queues[source]

    def run(self):
        while True:
            t = self.t
            if t > 2000000:
                raise RuntimeError("AXI stalled")
            for w in self.bank.complete(t):
                x = w.tx
                x.pending -= 1
                if not x.pending and x.pos == x.n:
                    self.advance(x, t)
            for event, x in self.future.pop(t, ()):
                if event == "release":
                    self.release(x)
                elif event == "B" or event.endswith("_B"):
                    self.queues[event][x.src].append(x)
                else:
                    self.enqueue(x)
            if self.end == t:
                self.done += 1
                self.end = -1
            if self.done < len(self.work) and self.end < 0:
                if not self.left[self.done]:
                    self.end = t + self.work[self.done]
                else:
                    self.stats["vlsu_wait"] += 1
            if not self.live and not any(self.q.values()) and self.done == len(self.work):
                break
            for which in ("cpu", "probe", "in", "out", "local"):
                self.offer(which)
            for ch, qs in self.queues.items():
                if qs:
                    self.grant(ch, qs)
            self.bank.grant(t)
            self.t += 1
        s = self.stats
        if (
            self.bank.dependencies
            or self.bank.returns
            or self.bank.queues
            or self.future
            or self.credits.live
            or self.buf
            or self.nlocal
            or any(self.queues.values())
            or s["retired"] != s["requests"]
        ):
            raise ArithmeticError("undrained")
        for name in ("cpu", "dma", "vlsu"):
            if s["payload_" + name] != s["delivered_" + name]:
                raise ArithmeticError(name)
        if not (
            s["payload_dma"]
            == s["ddr_dma"]
            == s["dma_private"] + s["dma_spm"]
            == s["dma_external"]
            == s["dma_local"]
        ):
            raise ArithmeticError("DMA conservation")
        if any(v > self.t for k, v in s.items() if k.startswith("busy_")):
            raise ArithmeticError("overbooked")
        s.update(
            cycles=self.t,
            compute=sum(self.work),
            bank_wait=self.bank.wait_cycles,
            bank_conflicts=self.bank.waited,
            arb_max=max((a.maximum for a in self.arbs.values()), default=0),
            contested=sum(a.contested for a in self.arbs.values()),
        )
        return s, self.hist, self.log
