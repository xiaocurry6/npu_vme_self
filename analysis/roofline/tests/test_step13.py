"""Port, quota, assembly, lifetime and layer regression checks."""
import os
from collections import Counter
import pytest

from experiments.step13 import ROOT, inputs, execute, matrix
from models.layout import Slot, candidate_slots
from models.sram import shared_organization
from simulator.engine import stage
from simulator.banks import Reassembly
from simulator.requests import rectangle, quota, Ownership, resident_inputs


@pytest.fixture(scope="module")
def source():
    return inputs(ROOT / "results" / os.getenv("ROOFLINE_RUN_ID", "gemm_20261215_r02"))[:2]


def a(depth=8):
    return dict(
        queue_words_per_flow=depth,
        read_latency=2,
        beat_B=16,
        dma_beat_B=32,
        vlsu_pct=100,
        dma_pct=100,
        input_slice_buffers=2,
        word_B=16,
    )


def slot(name, base=0, width=32, depth=32):
    return Slot(name, 0, 4, depth, 16, "stripe", base, 1, width, width, 0)


@pytest.mark.parametrize("base,expected", [(32, [0, 0, 0]), (64, [0, 1, 0])])
def test_grants(base, expected):
    load = list(rectangle(slot("A0", base), 0, 1, 16, 16, 0))
    pre = list(rectangle(slot("A1"), 0, 1, 32, 32))
    stats, log = stage([load, pre, []], [1], "1RW", "concurrent", False, a(), 10)
    assert [x["grant"] for x in log] == expected
    assert [x["bank"] for x in log] == [base // 16 % 4, 0, 1]
    assert log[0]["complete"] == 2
    assert log[1]["beat_complete"] == log[2]["beat_complete"] == max(expected) + 1
    assert stats["R"] == 16 and stats["W"] == 32
    assert stats["conflicts"] == max(expected)


def test_reassembly():
    rx = Reassembly()
    parts = list(rectangle(slot("A0", 7), 0, 1, 27, 32))[0][2]
    assert [x[-1] for x in parts] == [9, 16, 2]
    rx.begin(1, parts)
    assert rx.arrive(1, 2, b"xy", 1) is None
    assert rx.arrive(1, 0, b"1" * 9, 2) is None
    assert rx.arrive(1, 1, b"2" * 16, 4) == b"1" * 9 + b"2" * 16 + b"xy"
    assert rx.bytes == 27 and not rx.pending


def test_queue_tail():
    req = list(rectangle(slot("B0", 7, 51), 0, 1, 51, 32))
    opts = a(3)
    opts["read_latency"] = 4
    stats, log = stage([[], [], req], [], "1RW", "concurrent", False, opts, 12)
    assert stats["short_beats"] == 1 and stats["unaligned"] == 2 and stats["queue_hold"] > 0
    assert stats["R"] == 51 and stats["cycles"] == max(x["beat_complete"] for x in log)
    with pytest.raises(ValueError, match="beat cannot"):
        stage([[], req, []], [], "1RW", "concurrent", False, a(2))


def test_depth_and_ownership():
    with pytest.raises(ValueError, match="bank depth"):
        list(rectangle(slot("A0", 64, 32, 1), 0, 1, 32, 32))
    with pytest.raises(ValueError):
        list(rectangle(slot("A0"), 0, 1, 33, 32))
    o = Ownership()
    o.claim(["C0"], 1)
    with pytest.raises(ValueError, match="premature"):
        o.claim(["C0"], 2)
    with pytest.raises(ValueError, match="stale"):
        o.release(["C0"], 2)
    o.release(["C0"], 1)
    assert not o.live


def test_credit():
    for pct in (50, 65, 70, 80, 85, 90, 100):
        for start in (0, 13, 71):
            assert sum(quota(t, pct) for t in range(start, start + 100)) == pct
    opts = dict(a(), phase=1, dma_pct=65)
    _, log = stage(
        [[], list(rectangle(slot("A1"), 0, 1, 32, 32)), []], [], "1RW", "concurrent", False, opts, 3
    )
    assert log[0]["issue"] == 0


def test_instruction_tail():
    slots = {
        name: Slot(name, 0, 4, 32, 16, "stripe", base, 3, 48, 48, 0)
        for name, base in [("A0", 0), ("B0", 160)]
    }
    req, work = resident_inputs(slots, ["A0", "B0"], 19, 17, 3, 16, 16, 2, 8, 1)
    assert work == [18, 9] and sum(p[-1] for _, _, parts in req for p in parts) == 216
    with pytest.raises(ValueError, match="resident"):
        resident_inputs(slots, ["A0", "B0"], 33, 17, 3, 16, 16, 2, 8, 1)


def test_compatibility(source):
    cfg, cases = source
    jobs = list(matrix(cfg, cases))
    idx, job = next((i, x) for i, x in enumerate(jobs) if x[-1] == "compat")
    layout, r, log, line = execute((idx, job, cfg, cases[job[0]]))
    assert layout["high_water_B"] == "49168|49152"
    assert (r["cycles"], r["deadline_misses"], r["extra_cycles"]) == (9179168, 4, 0)
    assert r["R"] == r["W"] == 68 * 2**20 and r["outstanding"] == 0
    assert all(x["complete"] <= x["beat_complete"] for x in log)
    assert line[-1]["end"] == r["cycles"]
    assert len({tuple(map(str, x)) for x in jobs}) == len(jobs)


def test_organization(source):
    cfg, cases = source
    r = cases[cfg["control"]]
    for n, w in cfg["organizations"]:
        org = shared_organization(128, n, w)
        slots, banks = candidate_slots(r, org, "striped", "padded")
        assert sum(b["reserved_B"] for b in banks) == sum(s.size_B for s in slots.values())
        assert sum(b["padding_B"] for b in banks) > 0
    _, banks = candidate_slots(cases["j14125"], shared_organization(128, 4, 128), "grouped", "base")
    assert max(b["overflow_B"] for b in banks) > 0


def test_byte_enable_and_visibility():
    s = Slot("C0", 0, 4, 16, 32, "stripe", 0, 1, 48, 64, 0)
    writes = list(rectangle(s, 0, 1, 48, 16))
    opts = dict(a(), word_B=32)
    stats, log = stage([writes, [], []], [], "1RW", "concurrent", False, opts, 12)
    assert stats["partial_writes"] == 3 and stats["W"] == 48
    assert [r["byte_lane"] for r in log] == [0, 16, 0]
    assert all(r["complete"] == r["grant"] + 1 for r in log)


def test_mixed_tail_layer():
    from simulator.engine import simulate
    from simulator.metrics import paired

    r = dict(
        M=33,
        N=35,
        K=5,
        M_b=32,
        N_b=32,
        K_b=4,
        TE=16,
        KMAX=2,
        D=16,
        P_K=1,
        copies="222",
        port="1RW",
        spm_reserved_B=2 * (32 * 4 * 4 + 32 * 32 * 4),
    )
    slots, _ = candidate_slots(r, shared_organization(64, 4, 128), "striped", "offset")
    inputs = 2 * 5 * (33 * 2 + 35 * 2)
    outputs = 4 * 33 * 35
    r.update(
        dma_in_B=inputs,
        dma_out_B=outputs,
        ara_load_B=inputs,
        ara_store_B=outputs,
        spm_read_B=inputs + outputs,
        spm_write_B=inputs + outputs,
    )
    cfg = dict(assumptions=dict(a(), vlsu_pct=85, dma_pct=65))
    stats = [
        simulate(slots, r, (33, 35, 5), cfg, "concurrent", ideal)[0] for ideal in (False, True)
    ]
    result = paired(r, *stats)
    assert result["short_beats"] > 0 and result["outstanding"] == 0
    assert result["compute"] == 5 * 3 * 3
