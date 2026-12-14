"""Independent closed forms and a streaming audit of the saved grid and both minima."""
import csv
import os
from collections import Counter, defaultdict
from itertools import product
from math import ceil, isclose

import pytest

from experiments.common import ROOT, read_csv
from experiments.step05 import CONFIG, inputs, regression, sweep
from models import roofline as roof


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    base = ROOT / "results" / os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
    snap = base / "05_config.yaml"
    cfg, raw, _ = inputs(base, snap if snap.exists() else CONFIG)
    folder = base
    if not snap.exists():
        folder = tmp_path_factory.mktemp("sweep")
        sweep(cfg, folder)
    return cfg, raw, folder


def test_handover(data):
    cfg, raw, folder = data
    checks = regression(cfg, raw)
    assert Counter(r["step"] for r in checks) == {"01": 132, "02": 48, "03": 144, "04": 144}
    assert all(r["delta"] == 0 for r in checks)
    if (folder / "05_regression.csv").exists():
        assert read_csv(folder / "05_regression.csv") == [
            {k: str(v) for k, v in r.items()} for r in checks
        ]


@pytest.mark.parametrize(
    "spec,expected",
    [
        ((64, 64, 64, 32, "A", "none"), (272, 272, 272, 64)),
        ((128, 128, 64, 32, "B", "none"), (576, 2048, 1536, 192)),
        ((128, 128, 64, 32, "C", "none"), (1088, 1088, 1088, 160)),
        ((128, 128, 64, 32, "C", "AB"), (576, 1088, 576, 1152)),
        ((32, 128, 32, 32, "A", "none"), (336, 336, 336, 52)),
    ],
)
def test_block(data, spec, expected):
    cfg = data[0]
    plan, a = roof.setup(cfg, *spec)
    q, w, _ = roof.block(plan, a, cfg["copies"])
    assert (
        tuple(q[k] // 1024 for k in ("dma_B", "spm_read_B", "spm_write_B"))
        + (w[2, 2, 2]["spm_reserved_B"] // 1024,)
        == expected
    )
    assert q["partial_read_B"] == q["partial_write_B"]
    for copies, ws in w.items():
        assert ws["spm_peak_B"] <= ws["spm_reserved_B"]
        assert sum(n * ws[f"slot_{k}_B"] for n, k in zip(copies, "ABC")) == ws["spm_reserved_B"]


def test_limits(data):
    cfg = data[0]
    with pytest.raises(ValueError):
        roof.setup(cfg, 128, 128, 64, 32, "A", "none")
    p, a = roof.setup(cfg, 32, 32, 32, 16, "A", "none")
    q, _, _ = roof.block(p, a, cfg["copies"])
    v, failed = roof.demand(cfg, p, q, 32, 2, 80)
    assert v["shape_roof"] == 512 and "shape" in failed
    v, failed = roof.demand(cfg, p, q, 8, 2, 100)
    assert v["ara_load_B_per_cycle"] == 16 and "ara_load" not in failed
    assert v["ara_serial_over_port"]
    assert roof.screen(v, failed, 16)[1] == ["dma"]
    assert roof.screen(v, failed, 16.5)[1] == []


def test_profiles(data):
    _, _, folder = data
    n = 0
    with (folder / "05_profiles.csv").open() as f:
        for r in csv.DictReader(f):
            n += 1
            m, b, k, te, d, pk, u = map(
                int, [r[x] for x in ("M_b", "N_b", "K_b", "TE", "D", "P_K", "utilization_pct")]
            )
            count = 1024**2 // (m * b)
            c = m * b * 4
            independent = 2048 * (m + b)
            grouped = 2048 * (m * ceil(b / (2 * te)) + b * ceil(m / (2 * te)))
            ab = independent if r["strategy"] == "A" else grouped
            dma_in = grouped if (r["strategy"], r["keep"]) == ("C", "none") else independent
            partial = (1024 // k - 1) * c if r["strategy"] == "B" else 0
            assert int(r["blocks"]) == count
            assert int(r["dma_B"]) == (dma_in + c) * count
            assert int(r["spm_read_B"]) == (ab + partial + c) * count
            assert int(r["spm_write_B"]) == (dma_in + partial + c) * count
            assert int(r["matrix_tile_B"]) == 16 * te * te
            assert int(r["local_stage_B"]) == 4 * (min(te, m) + min(te, b))
            assert float(r["shape_roof"]) == min(te, d) ** 2 * pk
            for name in (
                "dma",
                "spm_read",
                "spm_write",
                "spm_total",
                "ara_load",
                "ara_store",
                "vrf_rw",
                "array_input",
            ):
                assert isclose(
                    float(r[name + "_mac_per_B"]) * float(r[name + "_B_per_cycle"]),
                    d * d * pk * u / 100,
                )
    assert n == 13120


def test_enumeration_decisions_and_frontier(data):
    _, _, folder = data
    axes = ([32, 64, 128, 256],) * 2 + (
        [32, 64, 128, 256, 1024],
        [16, 32, 64],
        [("A", "none"), ("B", "none"), ("C", "none"), ("C", "AB")],
        [4, 8, 16, 32],
        [1, 2],
        [80, 100],
        ["111", "221", "222"],
        [8, 12, 16, 32],
    )
    caps = (64, 128, 256, 512)
    minima = {}
    pass_counts = Counter()
    refs = {}
    points = {r["case_id"]: r for r in read_csv(folder / "05_shortlist.csv")}
    with (folder / "05_scan.csv").open() as f:
        for i, (r, key) in enumerate(zip(csv.DictReader(f), product(*axes), strict=True)):
            m, n, k, te, (strategy, keep), d, pk, u, copies, bw = key
            cid = r["case_id"]
            assert cid == f"s{i:06d}"
            assert [
                r[x]
                for x in (
                    "M_b",
                    "N_b",
                    "K_b",
                    "TE",
                    "strategy",
                    "keep",
                    "D",
                    "P_K",
                    "utilization_pct",
                    "copies",
                    "dma_eff",
                )
            ] == list(map(str, (m, n, k, te, strategy, keep, d, pk, u, copies, bw)))
            if i:
                assert sum(x != y for x, y in zip(key, refs[r["parent_case_id"]])) == 1
            refs[cid] = key
            if cid in points:
                assert all(points[cid][x] == v for x, v in r.items())
            if strategy == "A" and ceil(m / te) * ceil(n / te) > 4:
                assert r["reason"] == "residency" and not r["profile_id"]
                assert all(r[f"pass_{c}"] == "0" for c in caps)
                continue
            h, w = (
                (min(m, 2 * te), min(n, 2 * te)) if strategy == "C" and keep == "none" else (m, n)
            )
            size = (
                int(copies[0]) * 2 * (h + w) * (1024 if keep == "AB" else k)
                + int(copies[2]) * 4 * m * n
            )
            assert size == int(r["spm_reserved_B"]) >= int(r["spm_peak_B"])
            need = float(r["dma_B_per_cycle"])
            target = d * d * pk * u / 100
            ratios = {
                "shape": float(r["shape_roof"]) / target,
                "ara_load": 16 / float(r["ara_load_B_per_cycle"]),
                "ara_store": 16 / float(r["ara_store_B_per_cycle"]),
                "vrf_rw": 256 / float(r["vrf_rw_B_per_cycle"]),
                "spm_total": 256 / float(r["spm_total_B_per_cycle"]),
            }
            eligible = min(ratios.values()) >= 1
            ratios["dma"] = bw / need
            assert isclose(float(r["P_roof"]), target * min(ratios.values()))
            assert isclose(float(r["u_roof"]), min(ratios.values()) * u / 100)
            expected = [x for x, y in ratios.items() if y < 1]
            if size > 512 * 1024:
                expected.append("capacity")
            assert r["reason"] == "|".join(expected)
            assert (r["status"] == "reject") == bool(expected)
            for cap in caps:
                passed = eligible and need <= bw and size <= cap * 1024
                assert int(r[f"pass_{cap}"]) == passed
                pass_counts[cap] += passed
            if eligible:
                for sub in {"any", copies} - {"111"}:
                    if need <= bw:
                        x = (d, pk, u, sub, "min_capacity", bw)
                        minima[x] = min(minima.get(x, 1e9), size / 1024)
                    for cap in caps:
                        if size <= cap * 1024:
                            x = (d, pk, u, sub, "min_dma", cap)
                            minima[x] = min(minima.get(x, 1e9), need)
    assert len(refs) == 184320
    assert pass_counts == {64: 14208, 128: 25927, 256: 37966, 512: 51874}
    bounds = read_csv(folder / "05_bounds.csv")
    assert len(bounds) == 384
    for r in bounds:
        kind = r["kind"]
        key = (
            int(r["D"]),
            int(r["P_K"]),
            int(r["utilization_pct"]),
            r["subset"],
            kind,
            int(r["fixed"]),
        )
        if r["status"] == "no_solution":
            assert key not in minima and not r["case_id"]
        else:
            point = points[r["case_id"]]
            if kind == "min_capacity":
                assert int(point["dma_eff"]) == int(r["fixed"])
                value = float(point["spm_reserved_B"]) / 1024
            else:
                assert int(point["spm_reserved_B"]) <= int(r["fixed"]) * 1024
                value = float(point["dma_B_per_cycle"])
            assert value == minima.pop(key)
    assert not minima


def test_window_integration(data):
    folder = data[2]
    points = {r["case_id"]: r for r in read_csv(folder / "05_shortlist.csv")}
    assert {r["copies"] for r in points.values()} == {"111", "221", "222"}
    vols = defaultdict(Counter)
    peaks = defaultdict(Counter)
    with (folder / "05_windows.csv").open() as f:
        for x in csv.DictReader(f):
            cid = x["case_id"]
            span = (int(x["end_tick"]) - int(x["start_tick"])) * float(x["cycles_per_tick"])
            assert span > 0
            for name in ("read", "write", "total", "dma", "ara_load", "ara_store"):
                rate = float(x[name + "_B_per_cycle"])
                vols[cid][name] += rate * span
                peaks[cid][name] = max(peaks[cid][name], rate)
    assert vols.keys() == points.keys()
    for cid, r in points.items():
        count = 3 if r["copies"] == "222" else 1
        for name in peaks[cid]:
            field = ("spm_" if name in ("read", "write", "total") else "") + name + "_B_per_cycle"
            assert isclose(
                vols[cid][name], float(r[field]) * count * float(r["block_budget_cycles"])
            )
            assert peaks[cid][name] == float(r["max_" + name + "_B_per_cycle"])
