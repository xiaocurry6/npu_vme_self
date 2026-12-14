"""Step 01 acceptance criteria and input/recording safeguards."""

from dataclasses import asdict
from decimal import Decimal

import pytest
import yaml

from experiments.common import Run, read_csv, write_csv
from experiments.step01 import BASELINE, HAND, compare
from models.config import load_config
from tests.reference_cases import enumerate_segments, summarize

KiB = 1024


@pytest.fixture(scope="module")
def cases():
    return {c.case_id: c for c in load_config(BASELINE)[1]}


@pytest.fixture(scope="module")
def segments(cases):
    return {name: enumerate_segments(c) for name, c in cases.items()}


@pytest.fixture(scope="module")
def values(cases, segments):
    return {name: summarize(c, segments[name]) for name, c in cases.items()}


def test_hand_table(values):
    hand = read_csv(HAND)
    assert len(values) == len(hand) == 6
    assert {r["case_id"] for r in hand} == values.keys()
    for row in hand:
        key = row.pop("case_id")
        assert len(row) == 22
        assert values[key] == {k: Decimal(v) for k, v in row.items()}, key


def test_pk_changes_budget_only(values):
    one, two = values["pk1"], values["pk2"]
    assert (one["mac"], two["mac"]) == (32768, 32768)
    assert (one["budget_cycles"], two["budget_cycles"]) == (640, 320)
    assert (one["dma_B_per_cycle"], two["dma_B_per_cycle"]) == (Decimal("12.8"), Decimal("25.6"))
    for metric in one:
        if metric.endswith("_B"):
            assert one[metric] == two[metric], metric


def test_partial_sums_stay_in_spm(segments, values):
    for key in ("seg_a", "seg_b"):
        first, last = segments[key]
        assert (first["k_start"], first["k_stop"], last["k_start"], last["k_stop"]) == (
            0,
            32,
            32,
            64,
        )
        assert first["partial_read_B"] == last["partial_write_B"] == 0
        expected = 4 * KiB if key == "seg_b" else 0
        assert first["partial_write_B"] == last["partial_read_B"] == expected
        assert first["final_write_B"] == first["dma_out_B"] == 0
        assert last["final_write_B"] == last["dma_out_B"] == 4 * KiB
        assert values[key]["dma_B"] == 12 * KiB
        assert values[key]["spm_read_B"] == values[key]["spm_write_B"] == 12 * KiB + expected


def test_section_4_4(values, segments):
    a, b = values["reuse"], values["reload"]
    assert a["mac"] == 1048576
    assert a["budget_cycles"] == 10240
    assert a["spm_reserved_B"] == 48 * KiB
    assert a["dma_in_B"] == 64 * KiB
    assert a["dma_out_B"] == 16 * KiB
    assert a["dma_B"] == a["spm_read_B"] == a["spm_write_B"] == 80 * KiB
    assert a["dma_B_per_cycle"] == a["spm_read_B_per_cycle"] == a["spm_write_B_per_cycle"] == 8
    assert a["spm_total_B_per_cycle"] == 16
    assert b["spm_read_B"] == 144 * KiB
    for metric in (
        "dma_in_B",
        "dma_out_B",
        "dma_B",
        "spm_write_B",
        "spm_reserved_B",
        "budget_cycles",
    ):
        assert a[metric] == b[metric]
    for name, loads in (("reuse", 1), ("reload", 2)):
        assert len(segments[name]) == 8
        for i, s in enumerate(segments[name]):
            assert s["dma_a_B"] == s["dma_b_B"] == 4096
            assert s["load_a_B"] == s["load_b_B"] == loads * 4096
            assert s["dma_out_B"] == (16384 if i == 7 else 0)


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("units", "traffic", "bit"),
        ("units", "bytes_per_KiB", 1000),
        ("units", "bandwidth", "GB/s"),
        ("defaults", "utilization_pct", 0.8),
        ("defaults", "TE", 16),
        ("defaults", "K_b", 0),
        ("defaults", "input_B", 4),
        ("defaults", "copies_C", 1),
        ("defaults", "D", 8.0),
        ("defaults", "extra_B", False),
        ("cases", "P_K", True),
        ("cases", "P_K", 4),
        ("cases", "strategy", "C"),
        ("cases", "case_id", "pk1"),
        ("cases", "parent_case_id", "reuse"),
        ("cases", "M", -1),
        ("cases", "ab_loads", 2),
    ],
)
def test_reject_invalid_config(tmp_path, section, key, value):
    cfg, _ = load_config(BASELINE)
    target = cfg[section][1] if section == "cases" else cfg[section]
    target[key] = value
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(path)


def test_missing_hand_case(cases):
    with pytest.raises(ValueError, match="hand case"):
        compare("test", list(cases.values()), read_csv(HAND)[:-1])


def test_delta_direction_and_export(tmp_path, cases):
    run = Run("test", "01", tmp_path)
    hand = read_csv(HAND)
    next(r for r in hand if r["case_id"] == "pk1")["dma_B"] = "8191"
    raw, comparisons = compare(run.id, list(cases.values()), hand)
    assert len(raw) == 22
    assert len(comparisons) == 132
    path = run.results / "01_reference.csv"
    write_csv(path, comparisons)
    rows = read_csv(path)
    assert {r["unit"] for r in rows} == {"B", "MAC", "cycle", "segment", "B/cycle", "MAC/cycle"}
    assert {r["enumerated"] for r in rows if r["metric"] == "budget_cycles"} == {
        "320",
        "640",
        "10240",
    }
    mismatches = [r for r in rows if Decimal(r["delta"])]
    assert len(mismatches) == 1
    mismatch = mismatches[0]
    assert (mismatch["metric"], mismatch["unit"], mismatch["delta"]) == ("dma_B", "B", "1")
    for r in rows:
        c = cases[r["case_id"]]
        assert r["run_id"] == run.id
        for k, v in asdict(c).items():
            assert r[k] == ("" if v is None else str(v))
    with pytest.raises(FileExistsError):
        Run(run.id, "01", tmp_path)
    assert read_csv(path) == rows


@pytest.mark.parametrize("bad", ["", "../data", "/tmp", "x/y", ".."])
def test_run_id_is_a_single_component(tmp_path, bad):
    with pytest.raises(ValueError):
        Run(bad, "01", tmp_path)
