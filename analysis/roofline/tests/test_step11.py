import os
from itertools import product
from pathlib import Path
from xml.etree import ElementTree
import pytest
from experiments.step11 import CONFIG, source, scan, validate, chart
from models.feed import link


@pytest.fixture(scope="module")
def rows():
    cfg, model, _ = source(Path(os.environ.get("STEP11_CONFIG", CONFIG)))
    return scan("preview", cfg, model)


def test_direct():
    assert link(128, 16, effective_B_per_cycle=8) == link(128, 16, efficiency_pct=50)
    assert link(512, 16, efficiency_pct=50)["effective"] == 32
    for kwargs in (
        {},
        {"efficiency_pct": 101},
        {"effective_B_per_cycle": 0},
        {"efficiency_pct": 50, "effective_B_per_cycle": 8},
    ):
        with pytest.raises(ValueError):
            link(128, 16, **kwargs)


def test_grid(rows):
    assert validate(rows)["uncovered"] == 0
    keys = "control K D P_K vlsu_efficiency_pct dma_width_bit dma_efficiency_pct".split()
    assert {tuple(r[k] for k in keys) for r in rows} == set(
        product(
            ("two", "four"),
            (1024, 256),
            (8, 16),
            (1, 2),
            (70, 85, 100),
            (128, 256, 512),
            (50, 65, 80, 90),
        )
    )
    with pytest.raises(ValueError):
        validate(rows[:-1] + rows[:1])


def test_budget(rows):
    for r in rows:
        k = r["K"]
        peak = r["D"] ** 2 * r["P_K"]
        assert r["dma_in_B"] == r["ara_load_B"] == 65536 * k
        assert r["dma_out_B"] == r["ara_store_B"] == 4 * 2**20
        assert r["spm_total_B"] == 2 * r["dma_B"]
        for u in (80, 100):
            expect = peak * (1 / 16 + 4 / k) * u / 100
            assert r[f"dma_req{u}"] == pytest.approx(expect)
            assert r[f"vlsu_req{u}"] == pytest.approx(expect)
            assert r[f"vlsu_min_pct{u}"] == pytest.approx(expect * 100 / 16)
            assert r[f"dma_min_pct{u}"] == pytest.approx(expect * 800 / r["dma_width_bit"])
            assert r[f"segment_budget{u}"] * r["segments_per_block"] * r["blocks"] == pytest.approx(
                r["mac"] * 100 / (peak * u)
            )
        if k == 1024:
            assert r["dma_req80"] == {64: 3.4, 128: 6.8, 256: 13.6, 512: 27.2}[peak]
            if peak == 256:
                assert r["vlsu_min_pct80"] == 85
            if peak == 512:
                assert r["vlsu_gap80"] >= 11.2 and not r["pass_bound80"]


def test_roofs(rows):
    for r in rows:
        rate = min(
            r["dma_width_bit"] / 8 * r["dma_efficiency_pct"] / 100,
            16 * r["vlsu_efficiency_pct"] / 100,
            8 * r["banks"],
        )
        expected = min(r["peak"], rate / (1 / 16 + 4 / r["K"]), 256 / (1 / 8 + 1 / 16))
        assert r["P_roof"] == pytest.approx(expected)
        assert r["pass_bound80"] == (expected + 1e-8 >= r["peak"] * 0.8)
        assert r["vrf_req100"] == pytest.approx(r["peak"] * 3 / 16)
        assert r["array_req100"] == 4 * r["D"] * r["P_K"]
    assert {"dma->vlsu", "dma->shape|array", "dma->vlsu|spm"} <= {r["limit_change"] for r in rows}


def test_chart(tmp_path, rows):
    path = tmp_path / "preview.svg"
    chart(rows, path)
    assert "11_bandwidth.csv" in "".join(ElementTree.parse(path).getroot().itertext())


def test_handover(rows):
    for name, k, d, pk in product(("two", "four"), (1024, 256), (8, 16), (1, 2)):
        group = [r for r in rows if (r["control"], r["K"], r["D"], r["P_K"]) == (name, k, d, pk)]
        for met, reason, key in [
            (True, "fixed_capacity_min_dma", "dma_effective"),
            (False, "closest_failure", "gap_MAC_per_cycle80"),
        ]:
            choices = [r[key] for r in group if r["pass_bound80"] == met]
            assert [r[key] for r in group if r["selection_reason"] == reason] == (
                [min(choices)] if choices else []
            )
        assert all((r["gap_MAC_per_cycle80"] == 0) == r["pass_bound80"] for r in group)
