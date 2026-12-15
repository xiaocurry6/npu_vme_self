import os
from math import ceil, isclose
from experiments.step09 import ROOT, inputs, CONFIG, plan, placement
from experiments.common import read_csv
from simulator.sensitivity import quota, simulate

folder = ROOT / "results" / os.environ.get("ROOFLINE_RUN_ID", "gemm_20261214_r01")
cfg, prior, _ = inputs(folder, CONFIG)


def test_rate():
    for bw in (8, 12, 16, 32):
        assert sum(quota(i, bw) for i in range(64)) == 4 * bw


def test_sweep():
    rows = read_csv(folder / "09_sensitivity.csv")
    ids = {r["case_id"]: r for r in rows}
    assert len(rows) == len(ids) == 284
    assert set(ids) == {x[0] for x in plan(cfg)}
    for x in rows:
        m, n, k, d, pk, t = map(int, (x[a] for a in ("M", "N", "K", "D", "P_K", "cycles")))
        s = 4 // int(x["KMAX"])
        assert int(x["mac"]) == m * n * k
        assert int(x["ideal_cycles"]) == ceil(m / d) * ceil(n / d) * ceil(k / pk)
        q = s * k * (m * ceil(n / 64) + n * ceil(m / 64)) + 4 * m * n
        assert q == int(x["dma_B"]) == int(x["spm_read_B"]) == int(x["spm_write_B"])
        assert isclose(float(x["mac_per_cycle"]), m * n * k / t)
        assert t >= int(x["ideal_cycles"])
        assert all(m * n * k / t <= float(v) + 1e-10 for f, v in x.items() if f.endswith("_roof"))
        assert x["violation"] == "False"
        if x["parent_case_id"]:
            parent = ids[x["parent_case_id"]]
            assert [k for k in cfg["default"] if x[k] != parent[k]] == [x["axis"]]
            assert t - int(parent["cycles"]) == int(x["delta_cycles"])
        if x["scenario"] == "edge":
            assert int(x["short_beats"]) > 0 and x["last_tk"] == "1"
    for name in cfg["layers"]:
        for d, p, e, q in cfg["pairs"]:
            a, b = (ids[f"{name}_INT8_{i}_{j}"] for i, j in ((d, p), (e, q)))
            for key in (
                "peak",
                "precision",
                "TE",
                "M",
                "N",
                "K",
                "M_b",
                "N_b",
                "K_b",
                "dma_B",
                "policy",
            ):
                assert a[key] == b[key]
            assert d * d * p == e * e * q
    cov = read_csv(folder / "09_coverage.csv")
    assert len(cov) == 28 and all(
        r["planned"] == r["analytical"] == r["simulated"] and int(r["uncovered"]) == 0 for r in cov
    )


def test_stage_equivalence():
    slots, _ = placement(cfg, 2, cfg["default"])
    for bw in (8, 16):
        opts = dict(cfg["default"], dma=bw)
        args = ([17, 67, 65], 64, slots, 2, 8, 2, opts)
        a, b = simulate(*args), simulate(*args, variable=True)
        for key in ("cycles", "conflicts", "compute", "R", "W", "words", "port_lb", "input_wait"):
            assert a[key] == b[key]


def test_step08_replay():
    opts = cfg["default"]
    slots, _ = placement(cfg, 2, opts, kb=32, banks=2, capacity=64, word=32)
    original = next(r for r in prior if r["case_id"] == "tail_concurrent_banks")
    result = simulate([127, 125, 67], 32, slots, 2, 8, 2, opts)
    for key in ("cycles", "conflicts", "R", "W", "compute", "words"):
        assert result[key] == int(original[key])
