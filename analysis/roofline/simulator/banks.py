"""Independent bank ports, FIFO within each flow and rotating priority between flows."""
from collections import defaultdict, deque, Counter
from dataclasses import dataclass


@dataclass
class Word:
    uid: int
    flow: int
    direction: str
    bank: int
    row: int
    issue: int
    group: int = -1
    waited: bool = False
    record: dict = None


class Banks:
    def __init__(self, port, depth, ideal=False, latency=1):
        self.port = port
        self.depth = depth
        self.ideal = ideal
        self.latency = latency
        self.queues = {}
        self.turn = defaultdict(int)
        self.used = Counter()
        self.pending = Counter()
        self.waited = 0
        self.wait_cycles = 0
        self.returns = defaultdict(list)
        self.dependencies = defaultdict(deque)
        self.offered = Counter()

    def room(self, flow, count):
        return self.pending[flow] + count <= self.depth

    def issue(self, word):
        if not self.room(word.flow, 1):
            raise ValueError("queue full")
        self.pending[word.flow] += 1
        key = (word.bank, word.direction if self.port == "1R1W" else "*")
        self.offered[key] += 1
        self.queues.setdefault(key, defaultdict(deque))[word.flow].append(word)
        self.dependencies[word.bank, word.row].append(word.uid)

    def grant(self, t):
        for key, queues in list(self.queues.items()):
            while queues:
                ready = [
                    f
                    for f, q in queues.items()
                    if self.dependencies[q[0].bank, q[0].row][0] == q[0].uid
                ]
                if not ready:
                    break
                turn = self.turn[key]
                flow = min(ready, key=lambda f: (f - turn) % 3)
                w = queues[flow].popleft()
                if not queues[flow]:
                    del queues[flow]
                self.turn[key] = (flow + 1) % 3
                self.used[key] += 1
                end = t + (self.latency if w.direction == "R" else 1)
                self.returns[end].append(w)
                if w.record is not None:
                    w.record.update(grant=t, complete=end)
                if not self.ideal:
                    break
            if not queues:
                del self.queues[key]
            for q in queues.values():
                self.wait_cycles += len(q)
                for w in q:
                    if self.dependencies[w.bank, w.row][0] != w.uid:
                        if w.record is not None:
                            w.record["wait_reason"] = "same_address"
                        continue
                    if not w.waited:
                        w.waited = True
                        self.waited += 1
                        if w.record is not None:
                            w.record["wait_reason"] = "bank"

    def complete(self, t):
        words = self.returns.pop(t, [])
        for w in words:
            key = w.bank, w.row
            if self.dependencies[key].popleft() != w.uid:
                raise ArithmeticError("ordering")
            if not self.dependencies[key]:
                del self.dependencies[key]
            self.pending[w.flow] -= 1
        return words


class Reassembly:
    """A beat retires after every byte range has returned or become visible."""

    def __init__(self):
        self.pending = {}
        self.completed = 0
        self.bytes = 0

    def begin(self, tag, parts):
        if tag in self.pending or not parts:
            raise ValueError("invalid beat")
        offset = 0
        spans = {}
        for i, p in enumerate(parts):
            if p[0] != parts[0][0] + offset or p[-1] <= 0:
                raise ValueError("noncontiguous beat")
            spans[i] = (offset, p[-1])
            offset += p[-1]
        self.pending[tag] = (spans, bytearray(offset), [])

    def arrive(self, tag, index, data, t, record=None):
        spans, buf, records = self.pending[tag]
        start, size = spans.pop(index)
        if len(data) != size:
            raise ValueError("incorrect fragment size")
        buf[start : start + size] = data
        if record is not None:
            records.append(record)
        if spans:
            return None
        for rec in records:
            rec["beat_complete"] = t
        del self.pending[tag]
        self.completed += 1
        self.bytes += len(buf)
        return bytes(buf)
