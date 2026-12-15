import os
from itertools import product
import pytest
from experiments.step12 import ROOT, inputs, geometry, profile, details, COPIES
from models import roofline, traffic
from models.tiling import Tiling
from models.dma import Plan, generate


@pytest.fixture(scope="module")
def src():
    return inputs(ROOT / "results" / os.getenv("ROOFLINE_RUN_ID", "gemm_20261215_r02"))


def test_baseline(src):
    cfg, links, old, _ = src
    g = geometry(cfg, 1024, (64, 64, 128, 32), "A", "none", 2, COPIES)
    p = profile(g, 8, 2)
    assert old["64", "64", "128", "32", "A", "none", "8", "2", "222"]["case_id"] == "s063056"
    assert g[-1]["222"]["spm_reserved_B"] == 96 * 1024
    assert (p["load_req"], p["store_req"], p["dma_B"]) == (6.4, 0.4, 68 * 2**20)
    for b in links[1024, 8, 2]:
        assert details(p, b)["P_roof"] == pytest.approx(float(b["P_roof"]))


def test_strategies(src):
    cfg = src[0]

    def block(s, keep="none"):
        return geometry(cfg, 1024, (128, 128, 128, 32), s, keep, 2, COPIES)

    with pytest.raises(ValueError, match="residency"):
        block("A")
    b, c, ab = block("B"), block("C"), block("C", "AB")
    assert b[3]["partial_read_B"] == b[3]["partial_write_B"] == 7 * 128**2 * 4
    assert c[3]["partial_read_B"] == c[3]["partial_write_B"] == 0
    assert b[3]["dma_B"] == ab[3]["dma_B"] == 576 * 1024
    assert c[3]["dma_in_B"] == 2 * ab[3]["dma_in_B"] == 1024**2
    assert c[3]["ara_load_B"] == ab[3]["ara_load_B"] == 1024**2
    assert ab[-1]["222"]["spm_reserved_B"] == 1152 * 1024


@pytest.mark.parametrize("size,pk", [(1, 4), (2, 2), (4, 1)])
def test_precision(src, size, pk):
    g = geometry(src[0], 256, (128, 32, 32, 32), "A", "none", size, COPIES)
    p = profile(g, 16, pk)
    assert p["dma_in_B"] == size * 256 * (1024 * 8 + 1024 * 32)
    assert p["dma_out_B"] == 4 * 1024**2 and p["array_req"] == pytest.approx(
        0.8 * 2 * 16 * pk * size
    )
    assert p["vrf_rw_B"] == p["dma_in_B"] + 1024**2 * 256 * 2 * size // 32
    stride = 8 // (4 // size)
    regs = [b + i * stride for b in g[2]["source_bases"] for i in range(4 // size)]
    assert len(regs) == len(set(regs)) and max(regs) < 32


def test_tail(src):
    t = Tiling(65, 63, 257, 64, 64, 128, 32, 2, 4096)
    moves, segs = generate(Plan(t))
    assert sum(s["mac"] for s in segs) == 65 * 63 * 257
    assert sum(x["payload_B"] for x in moves) == 2 * 257 * (65 + 2 * 63) + 4 * 65 * 63
    assert (1, 31, 1) in t.instructions()
    with pytest.raises(ValueError, match="nonregular"):
        geometry(src[0], 257, (64, 64, 128, 32), "A", "none", 2, COPIES)


def test_windows(src):
    for s, copies in product("ABC", COPIES):
        g = geometry(src[0], 256, (64, 64, 32, 32), s, "none", 2, COPIES)
        events, period = roofline.scheduled_requests(g[1], g[2], tuple(map(int, copies)))
        assert traffic.totals([e for e in events if e["block_id"] == 0]) == g[3]
        assert all(
            e["live_from"] <= e["start_tick"] < e["end_tick"] <= e["live_until"] for e in events
        )
        for e in events:
            if e["tensor"] in "AB" and copies == "111":
                assert e["slot"].endswith("0")
        assert traffic.peak_window_rates(events)["DMA"] >= g[3]["dma_B"] / period


def test_bins(src):
    cfg, bands, _, _ = src
    g = geometry(cfg, 1024, (128, 128, 32, 64), "A", "none", 2, COPIES)
    p = profile(g, 16, 2)
    assert p["vlsu_req"] == 14.4 and p["dma_req"] == 14.4
    assert g[-1]["222"]["spm_reserved_B"] == 160 * 1024
    assert g[-1]["221"]["spm_reserved_B"] == 96 * 1024
    assert details(p, bands[1024, 16, 2][-1])["reason"] == ""
    assert "vlsu" in details(p, bands[1024, 16, 2][23])["reason"]
