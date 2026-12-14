"""Independent small-loop checks, step 01 handover and full step 02 scan invariants."""

import os
from collections import Counter
from fractions import Fraction
from itertools import product

import pytest

from experiments.common import ROOT, read_csv, write_csv
from experiments.step02 import CONFIG, calculate, inputs, regression
from models.array import analyze, instruction
from models.tiling import Tiling


def brute_force(t, d, pk):
    """Visit each block and instruction, counting actual chunks and scalar operations."""

    def chunks(length, block, width):
        for offset in range(0, length, block):
            values = list(range(offset, min(offset + block, length)))
            for i in range(0, len(values), width):
                yield values[i : i + width]

    shapes = Counter()
    cycles = mac = 0
    for rows, cols, depth in product(
        chunks(t.M, t.M_b, t.TE), chunks(t.N, t.N_b, t.TE), chunks(t.K, t.K_b, t.KMAX)
    ):
        shapes[len(rows), len(cols), len(depth)] += 1
        for i, j, k in product(
            range(0, len(rows), d), range(0, len(cols), d), range(0, len(depth), pk)
        ):
            cycles += 1
            for _ in product(rows[i : i + d], cols[j : j + d], depth[k : k + pk]):
                mac += 1
    return shapes, cycles, mac


@pytest.mark.parametrize(
    "dims,blocks,te,kmax",
    [
        ((11, 15, 13), (7, 9, 5), 4, 4),  # internal M/N/K boundaries and three tails
        ((1, 3, 1), (32, 32, 32), 16, 2),
        ((32, 32, 32), (32, 32, 32), 32, 2),
        ((19, 10, 6), (12, 7, 3), 8, 1),
    ],
)
@pytest.mark.parametrize("d,pk", [(4, 1), (8, 2), (16, 4)])
def test_small_direct_enumeration(dims, blocks, te, kmax, d, pk):
    tile = Tiling(*dims, *blocks, te, kmax, 4096)
    shapes, cycles, mac = brute_force(tile, d, pk)
    w, groups = analyze(tile, d, pk)
    assert tile.instructions() == shapes
    assert (w.mac, w.cycles) == (mac, cycles)
    for item in [w, *(work for _, work in groups.values())]:
        assert item.u_mn * item.u_k == item.utilization == item.p_shape / item.peak
        assert 0 < item.u_mn <= 1 and 0 < item.u_k <= 1
        assert item.mac + item.mn_idle + item.k_idle == item.slots


def test_k_restarts_at_each_block():
    # 3+3 cannot be executed as 2+2+2, even though the entire K is divisible by two.
    tile = Tiling(8, 8, 6, 8, 8, 3, 8, 2, 4096)
    assert tile.instructions() == {(8, 8, 2): 2, (8, 8, 1): 2}
    work, _ = analyze(tile, 8, 2)
    assert work.cycles == 4 and work.u_k == Fraction(3, 4)


def test_exact_threshold_and_unrounded_budget():
    work = instruction((4, 5, 2), 5, 2)
    assert work.target(80) == (40, 1, True)
    assert work.target(100) == (50, Fraction(4, 5), False)
    # A multi-cycle tk still counts only one instruction.
    assert instruction((8, 8, 4), 8, 1).cycles == 4


@pytest.mark.parametrize(
    "bad",
    [{"K_b": 0}, {"N": -1}, {"KMAX": 3}, {"TE": 7}, {"TE": 2048}, {"VLEN_bit": 30}, {"M": True}],
)
def test_invalid_tiling(bad):
    base = dict(M=32, N=32, K=32, M_b=32, N_b=32, K_b=32, TE=32, KMAX=2, VLEN_bit=4096)
    with pytest.raises(ValueError):
        Tiling(**(base | bad))


def test_invalid_array_and_target():
    for d, pk in [(0, 2), (4, -1), (True, 2)]:
        with pytest.raises(ValueError):
            instruction((8, 8, 2), d, pk)
    for pct in [0, 101, 0.8]:
        with pytest.raises(ValueError):
            instruction((8, 8, 2), 8, 2).target(pct)


@pytest.fixture(scope="module")
def scan():
    run = os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
    folder = ROOT / "results" / run
    config = folder / "02_config.yaml"
    cfg, cases, ref, _ = inputs(folder, config if config.exists() else CONFIG)
    rows, shapes = calculate(run, cfg)
    reg = regression(run, cases, ref, cfg["inherited"]["ara"]["VLEN_bit"])
    return folder, rows, shapes, reg


def test_previous_step_regression(scan):
    reg = scan[3]
    assert len(reg) == 24 and all(row["delta"] == 0 for row in reg)
    assert {r["parent_case_id"]: r["step02"] for r in reg if r["metric"] == "budget_cycles"} == {
        "pk1": 640,
        "pk2": 320,
        "seg_a": 640,
        "seg_b": 640,
        "reuse": 10240,
        "reload": 10240,
    }


def test_scan_and_parent_controls(scan):
    rows = scan[1]
    ids = {r["case_id"]: r for r in rows}
    assert len(ids) == len(rows) == 240
    for pct in [80, 100]:
        selected = [r for r in rows if r["utilization_pct"] == pct]
        assert Counter(r["scenario"] for r in selected) == {
            "main": 32,
            "m1": 32,
            "k513": 32,
            "d_gt_te": 8,
            "pk_gt_kmax": 16,
        }
        for precision, limit in [
            ("FP16->FP32", 2),
            ("BF16->FP32", 2),
            ("INT8->INT32", 4),
            ("FP32->FP32", 1),
        ]:
            points = {
                (r["D"], r["P_K"])
                for r in selected
                if r["scenario"] == "main" and r["precision"] == precision
            }
            assert points == {(d, p) for d in (4, 8, 16, 32) for p in (1, 2, 4) if p <= limit}
    for r in rows:
        assert r["M_b"] == r["N_b"] == r["K_b"] == 32
        assert r["LMUL"] == 1 and r["LMUL"] * r["KMAX"] <= 8
        if r["parent_case_id"]:
            parent = ids[r["parent_case_id"]]
            assert parent["utilization_pct"] == r["utilization_pct"]
            assert parent["precision"] == r["precision"]
            assert sum(parent[k] != r[k] for k in ("M", "N", "K", "TE", "D", "P_K")) == 1
        else:
            assert r["scenario"] == "main" and (r["D"], r["P_K"]) == (4, 1)


def test_expected_limits_and_budget(scan):
    for r in scan[1]:
        d, pk = r["D"], r["P_K"]
        scenario = r["scenario"]
        peak = d * d * pk
        mn = {"m1": Fraction(1, d), "d_gt_te": Fraction(1, 4)}.get(scenario, 1)
        k = {
            "k513": {1: 1, 2: Fraction(513, 514), 4: Fraction(513, 516)}[pk],
            "pk_gt_kmax": Fraction(r["KMAX"], pk),
        }.get(scenario, 1)
        assert r["u_mn"] == float(mn) and r["u_k"] == float(k)
        assert r["utilization"] == float(mn * k)
        assert r["peak_mac_per_cycle"] == peak
        assert r["shape_mac_per_cycle"] == float(peak * mn * k)
        pct = r["utilization_pct"]
        assert r["shape_reachable"] == (mn * k * 100 >= pct)
        assert r["shape_limited"] != r["shape_reachable"]
        assert (r["loss_reason"] == "none") == (mn * k == 1)
        assert r["target_mac_per_cycle"] == float(Fraction(pct * peak, 100))
        assert r["budget_cycles"] * peak * pct == 100 * r["mac"]
        if scenario == "main":
            assert (r["M"], r["N"], r["K"], r["TE"]) == (1024, 1024, 1024, 32)
            assert r["shape_mac_per_cycle"] == peak and r["ideal_cycles"] * peak == 1024**3


def test_raw_group_totals(scan):
    _, rows, shapes, _ = scan
    assert len(shapes) == len({(s["config_id"], s["tm"], s["tn"], s["tk"]) for s in shapes}) == 148
    for r in rows:
        items = [s for s in shapes if s["config_id"] == r["config_id"]]
        assert sum(s["count"] for s in items) == r["instructions"]
        for field in ("mac", "ideal_cycles", "mn_idle_slots", "k_idle_slots"):
            assert sum(s["count"] * s[field] for s in items) == r[field]
        assert r["mac"] == r["M"] * r["N"] * r["K"]
        assert (
            r["mac"] + r["mn_idle_slots"] + r["k_idle_slots"]
            == r["ideal_cycles"] * r["peak_mac_per_cycle"]
        )


def test_export_round_trip(scan, tmp_path):
    folder, rows, shapes, reg = scan
    for name, data in [("array", rows), ("shapes", shapes), ("regression", reg)]:
        path = tmp_path / f"02_{name}.csv"
        write_csv(path, data)
        assert len(read_csv(path)) == len(data)
        saved = folder / path.name
        if "ROOFLINE_RUN_ID" in os.environ or saved.exists():
            assert saved.read_bytes() == path.read_bytes()


def test_input_fingerprint_and_run_id(scan, tmp_path):
    folder = scan[0]
    copied = tmp_path / folder.name
    copied.mkdir()
    for name in ("01_manifest.json", "01_config.yaml", "01_reference.csv"):
        (copied / name).write_bytes((folder / name).read_bytes())
    inputs(copied, CONFIG)
    with (copied / "01_reference.csv").open("a") as f:
        f.write("\n")
    with pytest.raises(ValueError, match="changed step 01 input"):
        inputs(copied, CONFIG)
    other = copied.rename(tmp_path / "other")
    with pytest.raises(ValueError, match="same run"):
        inputs(other, CONFIG)


def test_tile_and_register_limits():
    # TE=16 produces four resident tiles for a 32-square block. Test a second,
    # smaller VLEN to exercise register grouping without assuming LMUL=1.
    t = Tiling(64, 64, 64, 32, 32, 32, 16, 2, 64)
    assert (t.resident_tiles, t.lmul) == (4, 4)
    assert t.lmul * t.KMAX == 8
