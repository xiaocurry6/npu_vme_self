import os
from xml.etree import ElementTree
import pytest
from experiments.common import ROOT, Run
from experiments.step10 import collect, index, inputs, FAIL, PASS, REJECT, publish

F = ROOT / "results" / os.getenv("ROOFLINE_RUN_ID", "gemm_20261214_r01")


@pytest.fixture(scope="module")
def results():
    return collect(F)


def test_evidence():
    assert len(inputs(F)) >= 9 * 5
    with pytest.raises(ValueError, match="duplicate"):
        index([dict(case_id="x")] * 2)


def test_grid(results):
    a, b, _, _ = results
    assert len(a) == len(b) == 75
    assert [r["case_id"] for r in a] == [r["case_id"] for r in b]
    assert sum(r["status"] == PASS for r in a[:32]) == 17
    assert all(r["shortfall_pp"] > 0 for r in a[32:64])
    for r, q in zip(a[:32], a[32:64]):
        assert r["parent_case_id"] == q["parent_case_id"]
        size = dict(FP16=2, BF16=2, INT8=1, FP32=4)[r["precision"].split("->")[0]]
        assert r["dma_min"] == pytest.approx((2 * size / 64 + 4 / 1024) * r["peak"] * 0.8)
        assert r["spm_KiB"] == 8 * (2 * size + 4)
        assert q["dma_min"] == pytest.approx(r["dma_min"] * 1.25)
    assert "vrf" in index(a)["square_FP16_32_2_u80"]["blocking_resources"]


def test_primary(results):
    a, b = map(index, results[:2])
    key = "two_concurrent_banks_u80"
    r, x = a[key], b[key]
    assert (
        r["step05_id"] == "s063056" and x["layout_id"] == "s063056_c128_1RW_n2_w128_striped_offset"
    )
    assert (r["status"], r["spm_KiB"], r["dma_min"]) == (PASS, 96, 6.8)
    assert r["cycles"] == a["four_concurrent_banks_u80"]["cycles"] == 9179168
    assert r["margin_cycles"] == 1306592
    assert (x["bank_max_B"], x["deadline_misses"], x["extra_cycles"]) == (49168, "4", "0")
    assert b["concentrated_concurrent_banks_u80"]["extra_cycles"] == "264419"
    assert a["padded_concurrent_banks_u80"]["spm_KiB"] == 106


def test_rejection(results):
    a, b = map(index, results[:2])
    key = REJECT + "_u80"
    r, x = a[key], b[key]
    assert r["step05_id"] == "s116740" and r["status"] == FAIL
    assert r["cycles"] is None and x["evidence"] == "仅解析评估"
    assert r["spm_KiB"] == 96 < r["capacity_KiB"]
    assert x["overflow_B"] == 16 * 1024 and x["bank_max_B"] == 80 * 1024


def test_charts_and_report(tmp_path, results):
    run = Run(F.name, "10", tmp_path)
    run.record["tests"] = dict(summary="preview")
    publish(run, *results)
    bounds = results[2]
    assert bounds[80, 16, 2, "min_capacity", 8]["spm_KiB"] == "2560.0"
    assert bounds[80, 16, 1, "min_dma", 256]["dma_B_per_cycle"] == "7.2"
    for name, label in [("roofline", "09 square_FP16_8_2"), ("capacity_bandwidth", "05_bounds")]:
        fig = ElementTree.parse(run.figures / f"10_{name}.svg")
        assert label in "".join(fig.getroot().itertext())
    report = next(run.reports.glob("*.md")).read_text()
    assert all(r["parent_case_id"] in report for r in results[0][:32])
