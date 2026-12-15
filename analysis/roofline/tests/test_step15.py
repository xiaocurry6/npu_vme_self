import os
import pytest
from experiments.step15 import (
    ROOT,
    collect,
    index,
    match,
    config_key,
    prepare,
    jobs,
    validate,
    timing_key,
    evaluate,
    host_addresses,
    annotate,
    START,
    GEOM,
    UNITS,
)


@pytest.fixture(scope="module")
def data():
    c, n, scan, h, _ = collect(ROOT / "results" / os.getenv("ROOFLINE_RUN_ID", "gemm_20261215_r02"))
    return c, n, jobs(c, scan, h), h


def test_unique(data):
    c, n, rows, _ = data
    assert len(index(rows)) == len({config_key(r) for r in rows}) == len(rows)
    with pytest.raises(ValueError, match="duplicate"):
        index(rows + [rows[0]])
    assert set((x["tier"], x["scene"]) for x in rows if x["group"] == "fixed") == {
        (t, s) for t in START for s in c["layers"]
    }


def test_missing_and_parameters(data):
    x = data[2][0]
    for y in (dict(x, K=256), dict(x, TE=16), dict(x, D=16), {}):
        with pytest.raises(ValueError):
            match(x, y, GEOM)
    with pytest.raises(KeyError):
        config_key({})
    with pytest.raises(ValueError):
        timing_key(dict(x, capacity_KiB=1))
    assert timing_key(x) == timing_key(dict(x, capacity_KiB=512))
    for k, v in [("dma", 256), ("arb", "WRR"), ("pressure", 10), ("topology", "T3"), ("banks", 4)]:
        assert timing_key(x) != timing_key(dict(x, **{k: v}))


def test_units_bound(data):
    c, _, rows, _ = data
    assert c["units"] == UNITS
    x = rows[0]
    assert x["R"] == 68 * 1024**2 and x["dma_min"] == 6.8 and x["spm_reserved_B"] == 96 * 1024
    valid = dict(
        x,
        mac_per_cycle=128,
        utilization=1,
        cycles=x["mac"] // 128,
        roof=128,
        high_water_B=49168,
        dma_payload_B=x["R"],
        vlsu_B=x["R"],
        spm_B=2 * x["R"],
        outstanding_end=0,
    )
    validate(valid)
    for y in [
        dict(valid, roof=100),
        dict(valid, mac_per_cycle=256),
        dict(valid, utilization=100),
        dict(valid, high_water_B=65537),
        dict(valid, outstanding_end=1),
    ]:
        with pytest.raises(ValueError):
            validate(y)


def test_evidence(data):
    c, n, rs, h = data
    refs = {r["step14_id"]: r for r in rs if r["group"] == "reference"}
    assert refs["x016"]["step12_id"] == "j07902"
    assert refs["x023"]["step13_id"] == "p0208"
    assert all(x["step11_id"] in h[0] for x in refs.values())
    assert all(x["step12_scan"] for x in refs.values())


def test_tail(data):
    c, n, rs, h = data
    r = prepare(c, "B", "edge", c["blocks"][0])
    assert r["mn_idle"] > 0 and r["k_idle"] > 0
    assert r["R"] == 2 * 513 * (127 * 4 + 255 * 2) + 4 * 127 * 255
    f = host_addresses(r)
    assert f(1, 0) == (128 * 127 * 2 % 4096, 128 * 255 * 2 % 4096, 0)
    assert f(5, 1) == (0, 128, 256)
    assert prepare(c, "B", "decode", c["blocks"][0])["u_mn"] == 0.125
    with pytest.raises(ValueError):
        prepare(c, "B", "square", c["blocks"][0], "FP32->FP32")


def test_short_run(data):
    c, n, rs, h = data
    c = dict(c, layers={"tail": [17, 19, 7]})
    for fmt in ("FP16->FP32", "INT8->INT32", "FP32->FP32"):
        r = prepare(c, "M3", "tail", c["blocks"][0], fmt)
        e = evaluate((n, r))
        assert e["outstanding_end"] == 0 and e["dma_payload_B"] == r["R"]
        assert e["hard_deadlines"] == (e["deadline_misses"] == 0)
