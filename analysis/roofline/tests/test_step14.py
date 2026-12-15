import os
import pytest
from experiments.step14 import ROOT, inputs, matrix, execute
from models.interconnect import Fabric
from simulator.axi import Credits, beats, bursts, background, Pipeline
from simulator.arbitration import Arbiter


@pytest.fixture(scope="module")
def src():
    return inputs(ROOT / "results" / os.getenv("ROOFLINE_RUN_ID", "gemm_20261215_r02"))[:2]


def test_ids():
    ids = Credits()
    a, b = [ids.acquire(s, "R", 1, i) for i, s in enumerate(("cpu", "dma"))]
    assert a[-1] == b[-1] == 0 and ids.acquire("cpu", "R", 1, 10) is None
    with pytest.raises(ArithmeticError):
        ids.retire(a, 1)
    ids.retire(a, 0)
    ids.retire(b, 1)
    assert not ids.live


def test_convert():
    for w in (16, 32, 64):
        parts = list(bursts(4080, 4073, 8190, w, 8))
        assert sum(p[2] for p in parts) == 8190
        for a, b, n, _, _ in parts:
            for addr in (a, b):
                assert addr // 4096 == (addr + n - 1) // 4096
                assert len(list(beats(addr, n, w))) <= 8
                assert sum(z for _, z in beats(addr, n, 32)) == n


@pytest.mark.parametrize("top", ["T1", "T2", "T3"])
def test_paths(top, src):
    c, refs = src
    f = Fabric(top, 32, 32, 32)
    assert f.widths["system"] == 16
    assert f.route("cpu", "DDR", "R")[-2:] == ("system", "cpu")
    assert f.route("cpu", "DMA_CFG", "W")[-1] == "control"
    for x in matrix(c):
        if x["topology"] == top and x["scenario"] == "three":
            r, _ = execute((c, x, refs[x["step13_case_id"]]))
            assert r["dma_in_B"] == r["dma_out_B"] == 8190
            assert r["cpu_requests"] == 256 and r["outstanding_end"] == 0
            assert r["page_splits"] >= 2 and r["requests"] == r["retired"]
            assert r["ddr_B"] == r["dma_payload_B"] + r["cpu_B"] + r["vlsu_B"]
            return
    pytest.fail()


def test_arbitration(src):
    c, _ = src
    for rule, expected in [("RR", "dvc"), ("fixed", "ddd"), ("WRR", "ddvvc")]:
        arb = Arbiter(rule, c["priority"], c["weights"])
        assert "".join(arb.grant(c["priority"], i)[0] for i in range(len(expected))) == expected


def test_pressure(src):
    c, refs = src
    row, slots = refs[c["reference"]]
    opts = dict(c, **c["defaults"], topology="T1")
    opts.update(outstanding=1, pressure=0)
    s, h, _ = Pipeline(opts, row, slots, ("dma", None, None, None, None, 0)).run()
    assert not h and s["credit_hold"] > 0 and s["busy_B"] > 0
    assert s["payload_dma"] == s["delivered_dma"] == 16380


def test_queue_and_unused_cpu(src):
    c, refs = src
    opts = dict(c, **c["defaults"], topology="T2")
    opts.update(fifo_B=512, pressure=0)
    r, slots = refs[c["reference"]]
    s, h, _ = Pipeline(opts, r, slots, ("dma", None, None, None, None, 0)).run()
    assert s["fifo_hold"] > 0 and s["retired"] == s["requests"]
    from simulator.metrics import fabric_metrics

    result = fabric_metrics(s, h, r, "dma", opts)
    assert all(result[k] is None for k in ("cpu_mean", "cpu_p95", "cpu_p99", "cpu_max_wait"))


def test_bg_replay(src):
    c, _ = src
    opts = dict(c, **c["defaults"])

    def sequence(top):
        return [(x.arrival, x.addr, x.rw) for x in background(dict(opts, topology=top), 4096)[0]]

    assert sequence("T1") == sequence("T2") == sequence("T3")
    assert sequence("T1")[1][0] == 16


def test_sweep(src):
    c, _ = src
    grid = matrix(c)
    assert len(grid) == 135
    for top in c["topologies"]:
        group = [x for x in grid if x["topology"] == top and x["scenario"] == "gemm"]
        for axis, choices in c["scan"].items():
            assert set(choices) == {
                x[axis]
                for x in group
                if all(x[k] == v for k, v in c["defaults"].items() if k != axis)
            }
