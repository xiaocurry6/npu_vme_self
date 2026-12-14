"""Step 03 reference totals, logical reuse, conservative lifetimes and handover."""

import os
from collections import Counter, defaultdict
from itertools import product

import pytest

from experiments.common import ROOT, write_csv
from experiments.step03 import CONFIG, calculate, inputs
from models.dma import Plan, closed_form, generate, totals
from models.tiling import Tiling
from models.working_set import working_set

KiB = 1024
MiB = 1024**2


@pytest.fixture(scope="module")
def scan():
    folder = ROOT / "results" / os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
    snapshot = folder / "03_config.yaml"
    *args, _ = inputs(folder, snapshot if snapshot.exists() else CONFIG)
    return folder, calculate(folder.name, *args)


def test_baseline_and_all_budgets(scan):
    _, data = scan
    rows = [r for r in data["dma"] if r["trace_id"] == "main"]
    assert len(rows) == 16
    assert {(r["D"], r["P_K"], r["utilization_pct"]) for r in rows} == set(
        product((4, 8, 16, 32), (1, 2), (80, 100))
    )
    for r in rows:
        assert r["M"] == r["N"] == r["K"] == 1024 and r["mac"] == 1073741824
        assert r["M_b"] == r["N_b"] == r["K_b"] == 64
        assert (r["strategy"], r["TE"], r["keep"]) == ("A", 32, "none")
        assert r["dma_a_B"] == r["dma_b_B"] == 32 * MiB
        assert r["dma_in_B"] == 64 * MiB and r["dma_out_B"] == 4 * MiB
        assert r["dma_B"] == r["independent_B"] == 71303168
        assert (r["blocks"], r["segments"]) == (256, 4096)
        assert r["slot_A_B"] == r["slot_B_B"] == 8192 and r["slot_C_B"] == 16384
        assert r["spm_peak_B"] == r["spm_reserved_B"] == 64 * KiB
        assert r["peak_epoch"] == 32
        assert r["budget_cycles"] * r["D"] ** 2 * r["P_K"] * r["utilization_pct"] == 100 * 1024**3
        assert r["dma_B_per_cycle"] == 71303168 / r["budget_cycles"]
    assert sorted(r["dma_B_per_cycle"] for r in rows if r["utilization_pct"] == 80) == [
        0.85,
        1.7,
        3.4,
        6.8,
        13.6,
        27.2,
        54.4,
        108.8,
    ]
    assert sorted(r["dma_B_per_cycle"] for r in rows if r["utilization_pct"] == 100) == [
        1.0625,
        2.125,
        4.25,
        8.5,
        17,
        34,
        68,
        136,
    ]


def test_block_and_layer_conservation(scan):
    data = scan[1]
    assert len({r["case_id"] for r in data["dma"]}) == len(data["dma"]) == 23
    by_id = {r["case_id"]: r for r in data["dma"]}
    blocks = defaultdict(list)
    for b in data["blocks"]:
        blocks[b["case_id"]].append(b)
    for case, r in by_id.items():
        if r["parent_case_id"]:
            assert r["parent_case_id"] in by_id
        assert len(blocks[case]) == r["blocks"]
        for name in (
            "mac",
            "budget_cycles",
            "dma_a_B",
            "dma_b_B",
            "dma_in_B",
            "dma_out_B",
            "dma_B",
        ):
            assert sum(b[name] for b in blocks[case]) == r[name]
        for b in blocks[case]:
            assert b["dma_out_B"] == 4 * b["m"] * b["n"]
            if b["trace_id"] == "main":
                assert b["dma_B"] == 272 * KiB
                assert b["dma_B_per_cycle"] == r["dma_B_per_cycle"]


@pytest.mark.parametrize("base,variant,tensor", [("mn", "keep_a", "A"), ("nm", "keep_b", "B")])
def test_retained_panels(scan, base, variant, tensor):
    data = scan[1]
    rows = {r["case_id"]: r for r in data["dma"]}
    a, b = rows[base], rows[variant]
    assert (b["parent_case_id"], b["order"]) == (base, a["order"])
    assert (a["dma_B"], b["dma_B"]) == (48 * KiB, 40 * KiB)
    assert a["dma_out_B"] == b["dma_out_B"] == 16 * KiB
    assert (a["spm_reserved_B"], b["spm_reserved_B"]) == (16 * KiB, 20 * KiB)
    retained = [x for x in data["buffers"] if x["trace_id"] == variant and x["tensor"] == tensor]
    assert len(retained) == 2 and all(x["valid_B"] == 4 * KiB for x in retained)
    assert [x["last_use_epoch"] - x["first_use_epoch"] for x in retained] == [3, 3]
    assert sum(s[f"hit_{tensor}"] for s in data["segments"] if s["trace_id"] == variant) == 4


def test_strategy_c_rereads_and_single_final_output(scan):
    data = scan[1]
    rows = {r["case_id"]: r for r in data["dma"]}
    for case, in_kib, reserved, peak in [
        ("b_panel", 32, 160, 96),
        ("c_reload", 64, 144, 80),
        ("c_keep", 32, 192, 96),
    ]:
        r = rows[case]
        assert r["dma_a_B"] == r["dma_b_B"] == in_kib * KiB // 2
        assert r["spm_reserved_B"] == reserved * KiB and r["spm_peak_B"] == peak * KiB
        assert r["dma_out_B"] == 64 * KiB and r["independent_B"] == 96 * KiB
        moves = [e for e in data["events"] if e["trace_id"] == case and e["tensor"] == "C"]
        assert len(moves) == 1 and moves[0]["last_epoch"] == r["segments"]
        if r["strategy"] == "C":
            assert r["segments"] == 8 and moves[0]["first_epoch"] == 2
            assert all(s["m"] == s["n"] == 64 for s in data["segments"] if s["trace_id"] == case)


def test_all_move_and_slot_links(scan):
    data = scan[1]
    events = {(x["trace_id"], x["event_id"]): x for x in data["events"]}
    buffers = {(x["trace_id"], x["allocation_id"]): x for x in data["buffers"]}
    assert len(events) == len(data["events"])
    assert len(buffers) == len(data["buffers"])
    fetched = Counter()
    for segment in data["segments"]:
        trace = segment["trace_id"]
        if segment["event_C"] is not None:
            output = events[trace, segment["event_C"]]
            assert output["tensor"] == "C" and output["charge_epoch"] == segment["epoch"]
            assert output["allocation_id"] == segment["allocation_C"]
            fetched[trace, output["event_id"]] += 1
        for tensor, axis in (("A", "m"), ("B", "n")):
            move = events[trace, segment[f"event_{tensor}"]]
            assert move["tensor"] == tensor and move["direction"] == "in"
            assert move["first_epoch"] <= segment["epoch"] <= move["last_epoch"]
            assert segment[f"hit_{tensor}"] == (move["first_epoch"] < segment["epoch"])
            assert (move["row0"], move["rows"]) == (segment["k0"], segment["k"])
            assert move["col0"] <= segment[axis + "0"]
            assert segment[axis + "0"] + segment[axis] <= move["col0"] + move["cols"]
            if not segment[f"hit_{tensor}"]:
                fetched[trace, move["event_id"]] += 1
    for key, e in events.items():
        assert fetched[key] == 1
        assert e["charge_epoch"] == e["first_epoch" if e["direction"] == "in" else "last_epoch"]
        assert e["payload_B"] == e["rows"] * e["cols"] * (4 if e["tensor"] == "C" else 2)
        buf = buffers[e["trace_id"], e["allocation_id"]]
        assert buf["alloc_epoch"] <= e["first_epoch"] <= e["last_epoch"] < buf["release_epoch"]


def test_sweep_lifetimes_independently(scan):
    data = scan[1]
    for trace in {r["trace_id"] for r in data["dma"]}:
        summary = next(r for r in data["dma"] if r["trace_id"] == trace)
        live = Counter()
        slots = {}
        for buf in data["buffers"]:
            if buf["trace_id"] != trace:
                continue
            slot = buf["slot"]
            assert buf["rows"] * buf["row_stride_B"] == buf["valid_B"] <= buf["slot_B"]
            if slot in slots:
                assert slots[slot]["release_epoch"] <= buf["alloc_epoch"]
                assert slots[slot]["allocation_id"] == buf["previous_allocation_id"]
            slots[slot] = buf
            for epoch in range(buf["alloc_epoch"], buf["release_epoch"]):
                live[epoch] += buf["slot_B"]
        assert max(live.values()) == summary["spm_peak_B"] <= summary["spm_reserved_B"]
        assert live[summary["peak_epoch"]] == summary["spm_peak_B"]


@pytest.mark.parametrize(
    "strategy,order,keep",
    [
        ("A", "MN", "none"),
        ("A", "MN", "A"),
        ("A", "NM", "B"),
        ("B", "MN", "none"),
        ("C", "MN", "none"),
        ("C", "MN", "AB"),
    ],
)
def test_small_tail_element_coverage(strategy, order, keep):
    # Directly enumerate coordinates, including short last blocks and K segments.
    edge = 8 if strategy == "A" else 12
    t = Tiling(15, 17, 7, edge, edge, 4, 4, 2, 4096)
    plan = Plan(t, strategy, order, keep)
    moves, segs = generate(plan)
    mac = Counter(
        (i, j, k)
        for s in segs
        for i in range(s["m0"], s["m0"] + s["m"])
        for j in range(s["n0"], s["n0"] + s["n"])
        for k in range(s["k0"], s["k0"] + s["k"])
    )
    assert mac == Counter(product(range(15), range(17), range(7)))
    c = Counter(
        (i, j)
        for e in moves
        if e["tensor"] == "C"
        for i in range(e["row0"], e["row0"] + e["rows"])
        for j in range(e["col0"], e["col0"] + e["cols"])
    )
    assert c == Counter(product(range(15), range(17)))
    if (strategy != "C" and keep == "none") or keep == "AB":
        assert totals(moves)["dma_B"] == closed_form(plan)
    for copies in [(1, 1, 1), (2, 2, 1), (2, 2, 2)]:
        _, ws = working_set(moves, copies)
        assert ws["spm_peak_B"] <= ws["spm_reserved_B"]


def test_reject_invalid_plans():
    t = Tiling(128, 128, 64, 128, 128, 32, 32, 2, 4096)
    with pytest.raises(ValueError, match="four resident"):
        Plan(t)
    with pytest.raises(ValueError, match="retention"):
        Plan(t, "C", "MN", "A")
    with pytest.raises(ValueError, match="adjacent"):
        Plan(Tiling(64, 64, 64, 32, 32, 32, 32, 2, 4096), "A", "MN", "B")


def test_reject_budget_mismatch(scan):
    folder = scan[0]
    cfg, cases, ref, arrays, shapes, _ = inputs(folder, CONFIG)
    arrays[0]["budget_cycles"] = "1"
    with pytest.raises(ValueError, match="computation differs"):
        calculate(folder.name, cfg, cases, ref, arrays, shapes)


def test_handover_and_export(scan, tmp_path):
    folder, data = scan
    assert len(data["regression"]) == 30
    assert all(r["delta"] == 0 for r in data["regression"])
    for key, rows in data.items():
        path = tmp_path / f"03_{key}.csv"
        write_csv(path, rows)
        saved = folder / path.name
        if "ROOFLINE_RUN_ID" in os.environ or saved.exists():
            assert path.read_bytes() == saved.read_bytes()


def test_prologue_handover_and_drain(scan):
    data = scan[1]
    buffers = {b["allocation_id"]: b for b in data["buffers"] if b["trace_id"] == "main"}
    for name, start, end in [
        ("A_seg_1", 0, 2),
        ("B_seg_16", 15, 17),
        ("A_seg_17", 16, 18),
        ("C_block_0", 16, 33),
        ("C_block_1", 32, 49),
        ("C_block_255", 4096, 4098),
    ]:
        b = buffers[name]
        assert (b["alloc_epoch"], b["release_epoch"]) == (start, end)
    at_peak = {b["slot"] for b in buffers.values() if b["alloc_epoch"] <= 32 < b["release_epoch"]}
    assert at_peak == {"A0", "A1", "B0", "B1", "C0", "C1"}
    assert [b["slot"] for b in buffers.values() if b["release_epoch"] > 4097] == ["C1"]


def test_reject_changed_upstream_file(scan, tmp_path):
    folder = scan[0]
    test_folder = tmp_path / folder.name
    test_folder.mkdir()
    for name in (
        "01_manifest.json",
        "01_config.yaml",
        "01_reference.csv",
        "02_manifest.json",
        "02_config.yaml",
        "02_array.csv",
        "02_shapes.csv",
    ):
        (test_folder / name).write_bytes((folder / name).read_bytes())
    inputs(test_folder, CONFIG)
    with (test_folder / "02_array.csv").open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="changed input: 02_array.csv"):
        inputs(test_folder, CONFIG)
