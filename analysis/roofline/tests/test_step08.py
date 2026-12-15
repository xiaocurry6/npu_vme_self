import pytest
from simulator.banks import Word, Banks
from simulator.engine import stage
from simulator.requests import Ownership, rectangle
from models.layout import Slot


def word(i, b=0, f=0, d="R", row=None):
    return Word(i, f, d, b, i if row is None else row, 0)


def test_parallel_and_read_delay():
    banks = Banks("1RW", 4, latency=2)
    banks.issue(word(1))
    banks.issue(word(2, 1))
    banks.grant(0)
    assert not banks.complete(1)
    assert len(banks.complete(2)) == 2


def test_round_robin_and_unique_wait():
    b = Banks("1RW", 4)
    for i in range(6):
        b.issue(word(i, f=i % 3))
    for t in range(6):
        b.grant(t)
        assert [w.uid for w in b.complete(t + 1)] == [t]
    assert b.waited == 5 and b.wait_cycles == 15


@pytest.mark.parametrize("port,expected", [("1RW", 1), ("1R1W", 2)])
def test_direction(port, expected):
    b = Banks(port, 4)
    b.issue(word(1))
    b.issue(word(2, f=1, d="W"))
    b.grant(0)
    assert len(b.complete(1)) == expected


def test_visibility():
    b = Banks("1R1W", 4)
    b.issue(word(1, d="W", row=0))
    b.issue(word(2, f=1, row=0))
    b.grant(0)
    assert [w.uid for w in b.complete(1)] == [1]
    b.grant(1)
    assert [w.uid for w in b.complete(2)] == [2]


def test_split_and_tail():
    s = Slot("A0", 0, 2, 64, 8, "stripe", 0, 1, 21, 24, 0)
    x = list(rectangle(s, 0, 1, 21, 16))
    assert [[v[-1] for v in b[2]] for b in x] == [[8, 8], [5]]
    assert [p[1] for p in x[0][2]] == [0, 1]


def test_backpressure():
    b = Banks("1RW", 1)
    b.issue(word(1))
    b.grant(0)
    with pytest.raises(ValueError):
        b.issue(word(2))
    b.complete(1)
    assert b.room(0, 1)


def test_overwrite():
    x = Ownership()
    x.claim(["C0"], 0)
    with pytest.raises(ValueError):
        x.claim(["C0"], 1)
    x.release(["C0"], 0)
    with pytest.raises(ValueError):
        x.check(["C0"], 0)


def test_short_kernel():
    cfg = dict(
        queue_words_per_flow=2, read_latency=1, beat_B=16, dma_B_per_cycle=16, input_slice_buffers=2
    )
    r = [(0, "A0", ((0, 0, 0, 0, 16),))]
    w = [(-1, "A1", ((32, 0, 2, 0, 16),))]
    actual, log = stage([r, w, []], [1], "1RW", "serial", False, cfg, 8)
    assert actual["cycles"] == 2 and actual["conflicts"] == 1
    assert [x["grant"] for x in log] == [0, 1]
    assert stage([r, w, []], [1], "1RW", "serial", True, cfg)[0]["conflicts"] == 0


def test_partial_beat_one_mac():
    from simulator.engine import simulate
    from simulator.metrics import summarize

    slots = {
        s: Slot(s, 0, 1, 64, 16, "stripe", i * 16, 1, 16, 16, 0)
        for i, s in enumerate(["A0", "B0", "C0"])
    }
    cfg = dict(
        assumptions=dict(
            queue_words_per_flow=2,
            read_latency=1,
            beat_B=16,
            dma_B_per_cycle=8,
            input_slice_buffers=2,
        )
    )
    s, _, _ = simulate(
        slots, dict(copies="111", K_b=32, port="1RW"), [1, 1, 1], cfg, "serial", False
    )
    # DMA load 4, two reads plus 1 MAC, one C write, DMA drain 2.
    assert s["cycles"] == 10 and s["words"] == 6
    assert summarize(s, s, [1, 1, 1])["R"] == 8


def test_layer_exports():
    import os
    from experiments.common import ROOT, read_csv
    from math import ceil

    folder = ROOT / "results" / os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
    if not (folder / "08_timing.csv").exists():
        pytest.skip("run entry point to audit the full sweep")
    rows = read_csv(folder / "08_timing.csv")
    assert len(rows) == 44
    ids = {r["case_id"]: r for r in rows}
    for r in rows:
        m, n, k = [int(r[x]) for x in "MNK"]
        byte_count = 2 * k * (m * ceil(n / 64) + n * ceil(m / 64)) + 4 * m * n
        assert int(r["R"]) == int(r["W"]) == byte_count
        assert int(r["outstanding"]) == int(r["stale"]) == 0
        assert int(r["cycles"]) == sum(
            int(r[x + "_cycles"]) for x in ("startup", "single_load", "segment", "store", "drain")
        )
        assert int(r["cycles"]) >= max(int(r["source_lb"]), int(r["compute"]))
        if r["no_conflict"] == "True":
            assert int(r["conflicts"]) == 0
        else:
            base = ids[r["parent_case_id"]]
            assert base["words"] == r["words"]
            assert int(r["cycles"]) - int(base["cycles"]) == int(r["extra_cycles"])
            assert float(r["busy_fraction"]) <= 1
            assert int(r["cycles"]) >= int(r["port_lb"])
        if m == 1024:
            assert int(r["words"]) == 2 * byte_count // min(16, int(r["word_bits"]) // 8)
            assert int(r["compute"]) == 8388608
    trace = read_csv(folder / "08_trace.csv")
    assert len(trace) > 50 and len({r["request_id"] for r in trace}) == len(trace)
    assert len({(r["grant"], r["bank"]) for r in trace}) == len(trace)
    for r in trace:
        assert int(r["ready"]) <= int(r["issue"]) <= int(r["grant"]) == int(r["complete"]) - 1
