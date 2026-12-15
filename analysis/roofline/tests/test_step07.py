"""Independent checks of allocation lifetimes, physical row ranges and word counts."""
import csv
import os
from collections import Counter, defaultdict
import pytest
from experiments.common import ROOT, read_csv
from experiments.step07 import CONFIG, inputs, calculate
from models.layout import Slot, lives, footprints, distribution


@pytest.fixture(scope="module")
def scan(tmp_path_factory):
    folder = ROOT / "results" / os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
    cfg_path = folder / "07_config.yaml"
    cfg, rows, demand, _ = inputs(folder, cfg_path if cfg_path.exists() else CONFIG)
    if not cfg_path.exists():
        folder = tmp_path_factory.mktemp("layouts")
        calculate(cfg, rows, demand, folder)
    return folder, rows, {r["case_id"]: r for r in read_csv(folder / "07_layout.csv")}


@pytest.mark.parametrize("mapping", ["linear", "stripe"])
@pytest.mark.parametrize("width", [8, 16, 32])
def test_address_mapping(mapping, width):
    s = Slot("B0", 2, 2, 32, width, mapping, width, 8, 128, 128 + width, width)
    counts = Counter()
    for offset in range(0, s.size_B, width):
        bank, row, lane = s.address(offset)
        q = offset // width + 1
        if mapping == "stripe":
            assert (bank, row, lane) == (2 + q % 2, q // 2, 0)
        else:
            assert (bank, row, lane) == (2 + (q // 32) % 2, (q // 64) * 32 + q % 32, 0)
        counts[bank] += 1
    for b in range(4):
        assert counts[b] == s.prefix(s.local_base_B + s.size_B, b) - s.prefix(s.local_base_B, b)
    assert [x[3] for x in s.split(width - 1, width + 2)] == [1, width, 1]
    with pytest.raises(ValueError):
        list(s.split(s.size_B - 1, 2))
    # Independently split every request, including row padding and sub-rectangles.
    cnt = Counter()
    for y in range(1, 6):
        for j in range(32, 96, 16):
            for b, _, _, _ in s.split(y * s.stride_B + j, 16):
                cnt[b] += 2
    assert distribution(s, 4, 160, 5, 64, 2, 16) == tuple(cnt[b] for b in range(4))


def test_alias_and_half_open():
    x = dict(slot="A0", rows=1, row_stride_B=16, slot_B=16, alloc_epoch=0, release_epoch=2)
    with pytest.raises(ValueError):
        lives([x, dict(x, alloc_epoch=1, release_epoch=3)])
    _, states = lives([x, dict(x, alloc_epoch=2, release_epoch=3)])
    assert states[("A0",)] == 0
    slot = Slot("A0", 0, 1, 4, 16, "stripe", 0, 1, 16, 16, 0)
    with pytest.raises(ArithmeticError):
        footprints({"A0": slot, "C0": slot}, states, 1)


def test_reference_and_cadence(scan):
    folder, _, _ = scan
    rows = read_csv(folder / "07_reference.csv")
    assert len(rows) == 34
    for tensor in "ABC":
        slots = [r["slot"] for r in rows if r["tensor"] == tensor]
        assert slots == [tensor + "0", tensor + "1"] * (1 if tensor == "C" else 8)
    for b in range(2):
        addresses = {
            r["slot"]: (int(r["base_B"]), int(r["size_B"]))
            for r in rows
            if int(r["base_bank"]) == b
        }
        assert sum(v for _, v in addresses.values()) == 24576
        assert all(
            b * 32768 <= addr < addr + length <= (b + 1) * 32768
            for addr, length in addresses.values()
        )
    assert (
        next(r["slot"] for r in rows if r["first_use_epoch"] == "8" and r["tensor"] == "A") == "A1"
    )
    assert (
        next(r["slot"] for r in rows if r["first_use_epoch"] == "8" and r["tensor"] == "C") == "C0"
    )


def test_stride_and_offsets(scan):
    folder, _, rows = scan
    stride = read_csv(folder / "07_stride.csv")
    assert len(stride) == 768
    for r in stride:
        i = int(r["input_row"])
        expected = (
            i % 4
            if r["variant"] == "padded"
            else int(r["variant"] == "offset" and r["slot"] == "B0")
        )
        assert int(r["bank"]) == expected
        assert int(r["bank_row"]) == int(r["address_B"]) // 64
        assert int(r["stride_B"]) == (144 if r["variant"] == "padded" else 128)
    prefix = "s063056_c128_1RW_n4_w128_striped_"
    assert int(rows[prefix + "padded"]["padding_B"]) == 2 * (128 + 128 + 64) * 16 == 10240
    assert int(rows[prefix + "offset"]["gap_B"]) == 16
    assert rows[prefix + "base"]["same_start_bank"] == "128"
    assert rows[prefix + "offset"]["same_start_bank"] == "0"


def test_whole_layer_intervals_and_bank_peaks(scan):
    folder, candidates, rows = scan
    assert len(candidates) == 1676 and len(rows) == sum(
        (4 if r["word_bits"] == "64" else 3)
        * (1 if r["banks"] == "1" else 2 if r["copies"] == "111" else 4)
        for r in candidates
    )
    last = {}
    changes = defaultdict(lambda: defaultdict(list))
    block_counts = Counter()
    count = 0
    with (folder / "07_lifetimes.csv").open() as f:
        for r in csv.DictReader(f):
            count += 1
            tid, name = r["trace_id"], r["slot"]
            lo, hi = int(r["alloc_epoch"]), int(r["release_epoch"])
            assert lo <= int(r["first_use_epoch"]) <= int(r["last_use_epoch"]) < hi
            until, prior = last.get((tid, name), (0, ""))
            assert until <= lo and r["previous_allocation_id"] == prior
            last[tid, name] = hi, r["allocation_id"]
            if r["tensor"] == "C":
                block_counts[tid] += 1
            changes[tid][lo].append((1, name))
            changes[tid][hi].append((-1, name))
    assert len(changes) == 43 and count == 478944
    states = defaultdict(set)
    for tid, times in changes.items():
        active = set()
        for t in sorted(times):
            for op, name in sorted(times[t]):
                if op == 1:
                    assert name not in active
                    active.add(name)
                else:
                    active.remove(name)
            states[tid].add(tuple(sorted(active)))
        assert not active
    ranges = defaultdict(list)
    with (folder / "07_slots.csv").open() as f:
        for x in csv.DictReader(f):
            cid = x["case_id"]
            s = Slot.from_record(x)
            assert s.address(0) == (int(x["base_bank"]), int(x["base_row"]), 0)
            assert s.base_B == int(x["base_B"])
            for bank in range(int(rows[cid]["banks"])):
                lo = s.prefix(s.local_base_B, bank)
                hi = s.prefix(s.local_base_B + s.size_B, bank)
                if hi > lo:
                    ranges[cid, bank].append((lo, hi, s.slot))
    usage = defaultdict(list)
    with (folder / "07_bank_usage.csv").open() as f:
        for x in csv.DictReader(f):
            cid = x["case_id"]
            intervals = sorted(ranges[cid, int(x["bank"])])
            assert all(a[1] <= b[0] for a, b in zip(intervals, intervals[1:]))
            width = int(rows[cid]["word_B"])
            end = intervals[-1][1] if intervals else 0
            assert end * width == int(x["high_water_B"])
            assert (end > int(x["depth_words"])) == (int(x["overflow_B"]) > 0)
            loads = {slot: (hi - lo) * width for lo, hi, slot in intervals}
            assert max(
                sum(loads.get(name, 0) for name in active) for active in states[x["trace_id"]]
            ) == int(x["live_peak_B"])
            usage[cid].append(x)
    by_parent = Counter()
    for cid, r in rows.items():
        by_parent[r["step06_case_id"]] += 1
        if r["parent_case_id"]:
            assert r["parent_case_id"] in rows
        assert block_counts[r["trace_id"]] == 1024**2 // (int(r["M_b"]) * int(r["N_b"]))
        banks = usage[cid]
        assert len(banks) == int(r["banks"])
        assert (
            sum(int(x["high_water_B"]) for x in banks)
            == int(r["footprint_B"])
            == int(r["spm_reserved_B"]) + int(r["padding_B"]) + int(r["gap_B"])
        )
        valid = all(int(x["free_B"]) >= 0 for x in banks)
        assert valid == (r["capacity_ok"] == "True") == (r["status"] != "overflow")
        if valid:
            assert (max(float(x["peak_ops_per_cycle"]) for x in banks) <= 1 + 1e-10) == (
                r["status"] == "static_fit"
            )
    for x in candidates:
        assert by_parent[x["case_id"]] == (
            (4 if x["word_bits"] == "64" else 3)
            * (1 if x["banks"] == "1" else 2 if x["copies"] == "111" else 4)
        )


def test_word_totals_and_counterexamples(scan):
    folder, _, rows = scan
    total = Counter()
    with (folder / "07_events.csv").open() as f:
        for e in csv.DictReader(f):
            total[e["trace_id"], e["direction"]] += int(e["length_B"])
    ops = Counter()
    with (folder / "07_bank_usage.csv").open() as f:
        for b in csv.DictReader(f):
            for d, k in [("R", "read_ops"), ("W", "write_ops")]:
                ops[b["case_id"], d] += int(b[k])
    for cid, r in rows.items():
        w = int(r["word_B"])
        for d in "RW":
            assert ops[cid, d] * min(w, 16) == total[r["trace_id"], d]
        assert int(r["partial_writes"]) == (ops[cid, "W"] if w == 32 else 0)
        assert int(r["cross_word_requests"]) == (int(r["requests"]) if w == 8 else 0)
    for policy, expected in (("pingpong", 1.2), ("grouped", 0.8), ("striped", 0.6)):
        r = rows[f"s063056_c128_1RW_n4_w64_{policy}_base"]
        assert float(r["peak_ops_per_cycle"]) == expected
    overflow = rows["s116740_c128_1RW_n2_w128_pingpong_base"]
    assert int(overflow["footprint_B"]) == 96 * 1024 and int(overflow["min_free_B"]) == -16 * 1024
    assert overflow["status"] == "overflow"


def test_alignment(scan):
    _, _, rows = scan
    for r in rows.values():
        assert (r["aligned"] == "False") == (
            r["word_bits"] == "64" and r["suffix"] in ("padded", "offset")
        )
    prefix = "s063056_c128_1RW_n4_w64_striped_"
    assert rows[prefix + "offset"]["aligned"] == "False"
    assert rows[prefix + "offset2"]["same_start_bank"] == "0"
    assert rows[prefix + "offset2"]["gap_B"] == "16"
    assert rows[prefix + "offset2"]["status"] == "static_fit"
