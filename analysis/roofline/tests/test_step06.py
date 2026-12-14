"""Independent conservation, port and export checks for the step 06 grid."""
import csv
import os
from collections import Counter, defaultdict
from math import ceil, isclose

import pytest

from experiments.common import ROOT, write_csv, read_csv
from experiments.step06 import CONFIG, calculate, inputs
from models.sram import SRAM


@pytest.fixture(scope="module")
def results():
    folder = ROOT / "results" / os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
    config = folder / "06_config.yaml"
    cfg, points, profiles, spans, _ = inputs(folder, config if config.exists() else CONFIG)
    return folder, points, calculate(cfg, points, profiles, spans)


@pytest.mark.parametrize(
    "bad",
    [
        (0, 1, 128, "1RW"),
        (64, 3, 128, "1RW"),
        (64, 2, 130, "1RW"),
        (64, 2, 128, "1R1W"),
        (64, 2, 128, "dual"),
        (64, 1, 128, "1RW", 0),
    ],
)
def test_invalid_macro(bad):
    with pytest.raises(ValueError):
        SRAM(*bad)


def test_shared_and_split():
    one, two, split = SRAM(64, 1, 128, "1RW"), SRAM(64, 2, 128, "1RW"), SRAM(64, 1, 128, "1R1W")
    assert one.peak == 16 and two.peak == split.peak == 32
    assert one.service(16, 16) == (1, 1, 2)
    assert split.service(16, 16) == (1, 1, 1)
    assert split.service(32, 0) == (2, 0, 2) and two.service(32, 0) == (2, 0, 1)
    assert one.service(1, 1) == (1, 1, 2)
    assert two.service(17, 17) == (2, 2, 2)
    assert one.min_banks(8, 8) == 1 and one.min_banks(8, 9) == 2
    assert split.min_banks(8, 9) == 1 and split.min_banks(17, 0) == 2
    assert one.service(0, 0) == (0, 0, 0)
    with pytest.raises(ValueError):
        one.service(-1, 1)


@pytest.mark.parametrize("bits", [64, 128, 256])
def test_byte_lanes(bits):
    width = bits // 8
    for enable in (True, False):
        macro = SRAM(64, 1, bits, "1RW", byte_write_enable=enable)
        for start in range(width):
            for length in (0, 1, width - 1, width, 2 * width, 3 * width + 3):
                words = Counter(i // width for i in range(start, start + length))
                tails = sum(v != width for v in words.values())
                assert macro.access(start, length, False) == (len(words), 0, 0)
                assert macro.access(start, length, True) == (
                    0 if enable else tails,
                    len(words),
                    tails,
                )


def test_geometry_and_mean(results):
    folder, points, data = results
    rows = data["sram"]
    ids = {r["case_id"]: r for r in rows}
    assert len(ids) == len(rows) == 335 * 15
    assert sum(map(len, points.values())) == 402
    assert {r["capacity_KiB"] for r in rows} == {64, 128, 256, 512}
    expected = {(w, n, "1RW") for n in (1, 2, 4, 8) for w in (64, 128, 256)} | {
        (w, 1, "1R1W") for w in (64, 128, 256)
    }
    seen = defaultdict(set)
    for r in rows:
        key = (r["step05_case_id"], r["capacity_KiB"])
        records = points[key]
        assert r["selection_ids"].split("|") == [x["selection_id"] for x in records]
        n, bits, port = r["banks"], r["word_bits"], r["port"]
        seen[key].add((bits, n, port))
        if r["parent_case_id"]:
            other = ids[r["parent_case_id"]]
            assert other["step05_case_id"] == key[0] and other["capacity_KiB"] == key[1]
            assert sum(r[k] != other[k] for k in ("banks", "port", "word_bits")) == 1
        assert r["capacity_B"] == key[1] * 1024 == r["bank_B"] * n
        assert r["depth_words"] * n * bits == r["capacity_B"] * 8
        assert r["capacity_pass"] == (int(r["spm_reserved_B"]) <= key[1] * 1024)
        assert r["capacity_margin_B"] == key[1] * 1024 - int(r["spm_reserved_B"])
        assert r["word_B"] * 8 == bits and r["allocation_B"] == r["word_B"]
        assert r["peak_B_per_cycle"] == n * bits // 8 * (2 if port == "1R1W" else 1)
        rr, ww = map(int, (r["layer_read_B"], r["layer_write_B"]))
        t = float(r["layer_budget_cycles"])
        demand = rr + ww if port == "1RW" else max(rr, ww)
        assert r["avg_min_banks"] == ceil(demand * 8 / (bits * t))
        assert r["avg_pass"] == (demand * 8 <= n * bits * t)
        assert isclose(r["avg_margin_B_per_cycle"], (n * bits * t - 8 * demand) / (8 * t))
        assert r["layer_service_cycles_lb"] == ceil(demand * 8 / (n * bits))
        blocks = int(r["M"]) * int(r["N"]) // (int(r["M_b"]) * int(r["N_b"]))
        assert r["block_service_cycles_lb"] == ceil(demand * 8 / (n * bits * blocks))
    assert set(seen) == points.keys() and all(v == expected for v in seen.values())


def test_all_windows(results):
    folder, _, data = results
    original = defaultdict(list)
    with (folder / "05_windows.csv").open() as f:
        for x in csv.DictReader(f):
            ticks = int(x["end_tick"]) - int(x["start_tick"])
            original[x["case_id"]].append(
                (
                    ticks * float(x["cycles_per_tick"]),
                    ticks * (float(x["ara_load_B_per_tick"]) + float(x["dma_out_B_per_tick"])),
                    ticks * (float(x["dma_in_B_per_tick"]) + float(x["ara_store_B_per_tick"])),
                )
            )
    assert sum(map(len, original.values())) == 86642
    orgs = {r["organization"]: r for r in data["sram"]}
    grouped = defaultdict(list)
    for w in data["windows"]:
        grouped[w["step05_case_id"], w["organization"]].append(w)
    assert len(grouped) == 323 * 15
    checked = {}
    for key, rows in grouped.items():
        cid, name = key
        ref = original[cid]
        org = orgs[name]
        width, n = org["word_B"], org["banks"]
        visited = set()
        failures = minimum = 0
        for r in rows:
            indices = list(map(int, r["interval_ids"].split("|")))
            assert len(indices) == r["occurrences"]
            t, rd, wr = ref[indices[0]]
            for i in indices:
                assert i not in visited and ref[i] == (t, rd, wr)
                visited.add(i)
            assert (
                isclose(t, r["budget_cycles"])
                and isclose(rd, r["read_B"])
                and isclose(wr, r["write_B"])
            )
            rw, ww = ceil(rd / width - 1e-9), ceil(wr / width - 1e-9)
            if org["port"] == "1RW":
                slots = ceil((rw + ww) / n)
                effective = rd + wr
            else:
                slots = max(rw, ww)
                effective = max(rd, wr)
            assert slots == r["service_cycles_lb"]
            minimum = max(minimum, ceil(effective / (t * width) - 1e-9))
            assert r["service_pass"] == (slots <= t + 1e-9)
            assert r["rate_pass"] == (effective <= n * width * t + 1e-7)
            if not r["service_pass"] or not r["rate_pass"]:
                failures += len(indices)
        assert len(visited) == len(ref)
        checked[key] = failures, minimum
    for r in data["sram"]:
        fails, minimum = checked[r["step05_case_id"], r["organization"]]
        assert (r["failed_intervals"], r["window_min_banks"]) == (fails, minimum)
        assert r["window_pass"] == (fails == 0)


def test_decisions_and_peers(results):
    data = results[2]
    by_id = {r["case_id"]: r for r in data["sram"]}
    for r in by_id.values():
        valid = not r["step05_reason"] and r["capacity_pass"] and r["avg_pass"] and r["window_pass"]
        assert r["eligible"] == valid == (not r["reason"])
        if r["organization"] == "1RW_n2_w128":
            peer = by_id[r["case_id"].replace("n2_w128", "n4_w64")]
            for k in ("peak_B_per_cycle", "depth_words", "avg_pass", "window_pass", "eligible"):
                assert r[k] == peer[k]
    assert all(r["eligible"] and r["handover"] for r in data["candidates"])
    assert {r["case_id"] for r in data["candidates"]} == {
        k for k, v in by_id.items() if v["handover"]
    }
    for point, n in (("s058448_c64", 3), ("s060752_c64", 2), ("s063056_c128", 2)):
        row = by_id[point + "_1RW_n2_w128"]
        assert row["avg_min_banks"] == 1 and row["window_min_banks"] == n
        assert row["avg_margin_B_per_cycle"] == 18.4
    assert by_id["s060752_c64_1RW_n2_w128"]["window_pass"]
    assert not by_id["s060752_c64_1R1W_n1_w128"]["window_pass"]
    assert by_id["s063056_c128_1RW_n2_w128"]["worst_service_cycles_lb"] == 1536
    assert by_id["s063056_c128_1RW_n2_w128"]["priority"] == "primary"


def test_export(results, tmp_path):
    folder, _, data = results
    for name, rows in data.items():
        path = tmp_path / f"06_{name}.csv"
        write_csv(path, rows)
        saved = folder / path.name
        if saved.exists() or "ROOFLINE_RUN_ID" in os.environ:
            assert path.read_bytes() == saved.read_bytes()
