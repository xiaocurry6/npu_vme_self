"""Conservation, logical timing, RTL bounds and independent directed checks."""

import os
from collections import Counter
from math import isclose

import pytest
import yaml

from experiments.common import ROOT, write_csv
from experiments.step04 import CONFIG, calculate, group_by, inputs
from models.feed import beat_payloads, instruction, register_groups
from models.traffic import ACTIONS, intervals, maxima, totals, windows

KIB = 1024
MIB = KIB**2


@pytest.fixture(scope="module")
def scan():
    folder = ROOT / "results" / os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
    snapshot = folder / "04_config.yaml"
    cfg, raw, _ = inputs(folder, snapshot if snapshot.exists() else CONFIG)
    return folder, raw, calculate(cfg, raw)


def test_main_and_controls(scan):
    _, raw, data = scan
    old = {r["case_id"]: r for r in raw["dma"]}
    ids = {r["case_id"]: r for r in data["traffic"]}
    assert len(ids) == len(data["traffic"]) == 92
    assert len([r for r in ids.values() if r["scenario"] == "main"]) == 64
    for r in ids.values():
        base = old[r["step03_case_id"]]
        assert r["budget_cycles"] == int(base["budget_cycles"])
        assert r["dma_B"] == int(base["dma_B"])
        if r["parent_case_id"]:
            assert r["parent_case_id"] in ids
        if r["scenario"] == "main":
            assert r["dma_B"] == r["spm_write_B"] == 68 * MIB
            assert r["spm_read_B"] == (68 if r["spm_mode"] == "reuse" else 132) * MIB
            assert r["ara_store_B"] == 4 * MIB
            assert r["partial_read_B"] == r["partial_write_B"] == 0
            assert r["vrf_input_write_B"] == r["ab_load_B"] == r["ara_load_B"]
            d, pk = int(r["D"]), int(r["P_K"])
            assert r["array_peak_B_per_cycle"] == 4 * d * pk
            assert r["array_input_B"] == 128 * MIB * (32 // d)
            assert r["vrf_read_B"] == (
                128 * MIB if r["vrf_mode"] == "local" else r["array_input_B"]
            )
            assert r["local_stage_B"] == (256 if r["vrf_mode"] == "local" else 0)


def test_event_integration_and_time_scaling(scan):
    _, raw, data = scan
    by_set = group_by(data["windows"], "window_set")
    by_phase = group_by(data["phases"], "spm_case_id")
    by_interval = group_by(data["intervals"], "window_set")
    slots = {(r["trace_id"], r["allocation_id"]): r for r in raw["buffers"]}
    for name, events in by_set.items():
        expected = Counter()
        for i, e in enumerate(events):
            assert i == e["window_id"]
            assert (e["source"], e["direction"]) == ACTIONS[e["action"]]
            assert e["length_B"] == e["rows"] * e["row_B"] * e["repeat"]
            assert e["ref_budget_cycles"] == e["ref_deadline_cycle"] - e["ref_ready_cycle"] > 0
            slot = slots[e["trace_id"], e["allocation_id"]]
            assert e["slot"] == slot["slot"]
            assert e["prior_allocation"] == slot["previous_allocation_id"]
            if e["prior_allocation"]:
                prior = slots[e["trace_id"], e["prior_allocation"]]
                assert prior["slot"] == e["slot"]
                assert int(prior["release_epoch"]) <= int(slot["alloc_epoch"])
            assert 0 <= e["offset_B"]
            assert e["offset_B"] + (e["rows"] - 1) * e["row_stride_B"] + e["row_B"] <= int(
                slot["valid_B"]
            )
            assert (
                int(slot["alloc_epoch"]) * 8
                <= e["start_tick"]
                < e["end_tick"]
                <= int(slot["release_epoch"]) * 8
            )
            for dep in filter(None, e["depends_on"].split("|")):
                assert int(dep) < i and events[int(dep)]["end_tick"] <= e["start_tick"]
            if e["action"] != "dma_in":
                assert e["depends_on"]
            expected[e["action"]] += e["length_B"]
        assert set(expected) == set(ACTIONS)
        for action in ACTIONS:
            restored = sum(
                (r["end_tick"] - r["start_tick"]) * r[action + "_B_per_tick"]
                for r in by_interval[name]
            )
            assert isclose(restored, expected[action], rel_tol=1e-12)
        for r in data["traffic"]:
            if r["window_set"] != name:
                continue
            assert expected["dma_in"] + expected["dma_out"] == r["dma_B"]
            assert expected["ara_load"] + expected["dma_out"] == r["spm_read_B"]
            assert expected["ara_store"] + expected["dma_in"] == r["spm_write_B"]
            assert sum(expected.values()) == r["spm_total_B"]
            assert sum(p["length_B"] for p in by_phase[r["spm_case_id"]]) == r["spm_total_B"]
            assert (
                r["max_total_B_per_cycle"]
                == max(x["total_B_per_tick"] for x in by_interval[name]) / r["cycles_per_tick"]
            )


def test_blocks_and_reused_inputs(scan):
    _, raw, data = scan
    old = {(r["case_id"], int(r["block_id"])): r for r in raw["blocks"]}
    assert len(data["blocks"]) == 2 * len(old)
    for key, blocks in group_by(data["blocks"], "spm_case_id").items():
        ref = next(r for r in data["traffic"] if r["spm_case_id"] == key)
        for field in ("spm_read_B", "spm_write_B", "dma_B", "budget_cycles"):
            assert sum(b[field] for b in blocks) == ref[field]
        for b in blocks:
            assert b["dma_B"] == int(old[b["step03_case_id"], b["block_id"]]["dma_B"])
    t = {r["case_id"]: r for r in data["traffic"]}
    for keep, base in (("keep_a", "mn"), ("keep_b", "nm"), ("c_keep", "c_reload")):
        a, b = (t[f"{k}_reuse_local"] for k in (keep, base))
        assert a["dma_in_B"] < b["dma_in_B"]
        assert a["ab_load_B"] == b["ab_load_B"]


def test_partial_sums(scan):
    for r in scan[2]["traffic"]:
        size = int(r["M"]) * int(r["N"]) * 4
        assert r["final_write_B"] == r["dma_out_B"] == size
        if r["strategy"] == "B":
            assert r["partial_read_B"] == r["partial_write_B"] == 64 * KIB
            assert r["ara_store_B"] == 128 * KIB
        else:
            assert r["partial_read_B"] == r["partial_write_B"] == 0
    for mode in ("reuse", "reload"):
        rows = [e for e in scan[2]["windows"] if e["window_set"] == f"b_panel_{mode}"]
        for phase in ("spill", "restore", "final_store"):
            events = [e for e in rows if e["phase"] == phase]
            assert {e["offset_B"] for e in events} == {0, 256, 32768, 33024}
            assert sum(e["length_B"] for e in events) == 65536
        assert len([e for e in rows if e["action"] == "dma_out"]) == 1


@pytest.mark.parametrize("mode,read", [("reuse", 80), ("reload", 144)])
def test_section_44(mode, read):
    # One independent legacy 64x64 output block, eight K segments.
    from models.dma import Plan, generate
    from models.tiling import Tiling
    from models.working_set import working_set

    events, segments = generate(Plan(Tiling(64, 64, 256, 64, 64, 32, 32, 2, 4096)))
    buffers, _ = working_set(events)
    cfg = yaml.safe_load(CONFIG.read_text())
    case = dict(TE=32, K=256, strategy="A", input_B=2, output_B=4)
    q = totals(windows(segments, events, buffers, case, mode, cfg["assumptions"]))
    assert q["spm_read_B"] == read * KIB
    assert q["dma_B"] == q["spm_write_B"] == 80 * KIB
    assert q["spm_total_B"] / 10240 == (16 if mode == "reuse" else 22.4)


@pytest.mark.parametrize("edge,segments", [(32, 2), (128, 1), (128, 3)])
def test_spill_restore_order(edge, segments):
    from models.dma import Plan, generate
    from models.tiling import Tiling
    from models.working_set import working_set

    k = 32 * segments
    events, steps = generate(Plan(Tiling(edge, edge, k, edge, edge, 32, 32, 2, 4096), "B"))
    buffers, _ = working_set(events)
    cfg = yaml.safe_load(CONFIG.read_text())
    case = dict(TE=32, K=k, strategy="B", input_B=2, output_B=4)
    rows = windows(steps, events, buffers, case, "reuse", cfg["assumptions"])
    q = totals(rows)
    size = edge * edge * 4
    assert q["partial_read_B"] == q["partial_write_B"] == (segments - 1) * size
    assert q["ara_store_B"] == segments * size
    assert q["dma_out_B"] == q["final_write_B"] == size
    for e in rows:
        if e["phase"] == "restore":
            dep = rows[int(e["depends_on"])]
            assert dep["phase"] == "spill" and dep["offset_B"] == e["offset_B"]
            assert dep["epoch"] == e["epoch"] - 1 and dep["end_tick"] <= e["start_tick"]
    if edge == 32 and segments == 2:
        assert q["spm_read_B"] == q["spm_write_B"] == 16 * KIB
        assert q["dma_B"] == 12 * KIB


def test_same_time_peaks(scan):
    r = next(r for r in scan[2]["traffic"] if r["case_id"] == "dma_fp16_d8_p2_u80_reuse_local")
    assert r["spm_total_B_per_cycle"] == 13.6 and r["max_total_B_per_cycle"] == 25.6
    assert r["max_read_B_per_cycle"] + r["max_write_B_per_cycle"] > r["max_total_B_per_cycle"]
    assert (r["max_offered_read_B"], r["max_offered_write_B"], r["max_offered_total_B"]) == (
        32,
        32,
        48,
    )
    assert r["max_one_per_source_B"] == 32
    assert r["max_ara_rw_B_per_cycle"] == 19.2
    # Disjoint read and write peaks may never be added.
    events = [
        dict(start_tick=i, end_tick=i + 1, length_B=16, action=action)
        for i, action in enumerate(("ara_load", "ara_store"))
    ]
    peaks = maxima(intervals(events, 16, 16))
    assert peaks["total_B_per_tick"] == peaks["offered_total_B"] == 16


@pytest.mark.parametrize(
    "shape,d,pk",
    [((32, 32, 2), 4, 2), ((32, 32, 2), 32, 1), ((9, 13, 1), 8, 2), ((1, 1, 1), 16, 2)],
)
def test_vrf_direct_broadcast(shape, d, pk):
    tm, tn, tk = shape
    inst = instruction(shape, d, pk, 2, 32)
    inputs = []
    for i in range(0, tm, d):
        for j in range(0, tn, d):
            for k in range(0, tk, pk):
                inputs.append(
                    (len(range(i, min(i + d, tm))) + len(range(j, min(j + d, tn))))
                    * len(range(k, min(k + pk, tk)))
                    * 2
                )
    assert sum(inputs) == inst["broadcast_B"]
    assert max(inputs) == inst["array_active_peak_B_per_cycle"]
    assert inst["local_B"] == tk * (tm + tn) * 2
    assert inst["broadcast_word_B"] >= inst["broadcast_B"] >= inst["local_B"]
    if d == 4:
        assert inst["broadcast_word_B"] == 4 * inst["broadcast_B"]


def test_register_group_conflict():
    cfg = yaml.safe_load(CONFIG.read_text())
    a = cfg["assumptions"]
    assert set(register_groups((32, 32, 2), cfg["rtl"], a)) == set(range(8, 16))
    with pytest.raises(ValueError):
        register_groups((32, 32, 2), cfg["rtl"], dict(a, source_bases=[8, 8, 10, 11]))


@pytest.mark.parametrize(
    "offset,size,store,expected",
    [
        (0, 64, False, [(16,) * 4]),
        (4, 32, False, [(12, 16, 4)]),
        (4092, 32, False, [(4,), (16, 12)]),
        (4, 32, True, [(4,) * 8]),
        (0, 4098, False, [(16,) * 256, (2,)]),
    ],
)
def test_rvv_payload_split(offset, size, store, expected):
    assert list(beat_payloads(offset, size, 16, 4096, 256, store)) == expected


def test_snapshot_export(scan, tmp_path):
    folder, _, data = scan
    for name, rows in data.items():
        path = tmp_path / f"04_{name}.csv"
        write_csv(path, rows)
        saved = folder / path.name
        if "ROOFLINE_RUN_ID" in os.environ or saved.exists():
            assert path.read_bytes() == saved.read_bytes()


def test_ara_vector_and_vrf_limits(scan):
    data = scan[2]
    for w in data["windows"]:
        if w["source"] == "Ara":
            assert w["ara_vector_B"] == (128 if w["tensor"] == "C" else 64)
            assert (
                w["ara_vectors"] * w["ara_vector_B"] == w["length_B"] == w["ara_ideal_beats"] * 16
            )
    for r in data["traffic"]:
        assert r["ara_load_over_port"] == (r["ara_load_B"] > r["budget_cycles"] * 16)
        assert r["ara_store_over_port"] == (r["ara_store_B"] > r["budget_cycles"] * 16)
        assert r["ara_serial_over_port"] == (
            r["ara_load_B"] + r["ara_store_B"] > r["budget_cycles"] * 16
        )
        assert r["vrf_bank_limit_B_per_cycle"] == 256
        assert r["vrf_word_rw_over_limit"] == (
            r["vrf_word_read_B"] + r["ab_load_B"] > r["budget_cycles"] * 256
        )
