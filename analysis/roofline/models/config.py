"""Input contract for the six small, full-block reference cases only."""

from dataclasses import asdict, dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Case:
    case_id: str
    parent_case_id: str | None
    M: int
    N: int
    K: int
    M_b: int
    N_b: int
    P_K: int
    strategy: str
    ab_loads: int
    scope: str
    precision: str
    input_B: int
    output_B: int
    D: int
    TE: int
    KMAX: int
    K_b: int
    utilization_pct: int
    copies_A: int
    copies_B: int
    copies_C: int
    extra_B: int


UNITS = dict(
    work="MAC",
    time="cycle",
    traffic="B",
    throughput="MAC/cycle",
    bandwidth="B/cycle",
    capacity="KiB",
    bytes_per_KiB=1024,
)
# Fixed inputs are part of the contract with the independently tabulated hand values.
FIXED = {
    "units": UNITS,
    "ara": dict(NrLanes=4, VLEN_bit=4096, ELEN_bit=64, port_bit=128),
    "layout": dict(A="KxM", B="KxN", C="MxN", initial_C="zero"),
    "defaults": dict(
        scope="output_block",
        precision="FP16->FP32",
        input_B=2,
        output_B=4,
        D=8,
        TE=32,
        KMAX=2,
        K_b=32,
        utilization_pct=80,
        copies_A=2,
        copies_B=2,
        copies_C=2,
        extra_B=0,
    ),
}
# Control, variant, only permitted change, layer dimensions, output block edge.
PAIRS = [
    ("pk1", "pk2", "P_K", (32, 32, 32), 32),
    ("seg_a", "seg_b", "strategy", (32, 32, 64), 32),
    ("reuse", "reload", "ab_loads", (1024, 1024, 256), 64),
]


def metric_unit(metric: str) -> str:
    if metric.endswith("_B"):
        return UNITS["traffic"]
    if metric.endswith("_B_per_cycle"):
        return UNITS["bandwidth"]
    if metric.endswith("_mac_per_cycle"):
        return UNITS["throughput"]
    return {"segments": "segment", "mac": UNITS["work"], "budget_cycles": UNITS["time"]}[metric]


def load_config(path: Path) -> tuple[dict, list[Case]]:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict) or cfg.keys() != FIXED.keys() | {"cases"}:
        raise ValueError("expected units, ara, layout, defaults and cases")
    for key, expected in FIXED.items():
        values = cfg[key]
        if values != expected or any(type(values[k]) is not type(v) for k, v in expected.items()):
            raise ValueError(f"invalid step 01 {key}, expected {expected}")

    if not isinstance(cfg["cases"], list):
        raise ValueError("cases must be a list")
    cases = {}
    for row in cfg["cases"]:
        try:
            case = Case(**cfg["defaults"], **row)
        except TypeError as exc:
            raise ValueError(f"invalid case fields: {exc}") from exc
        if type(case.case_id) is not str or case.case_id in cases:
            raise ValueError(f"invalid or duplicate case_id: {case.case_id}")
        for name in ("M", "N", "K", "M_b", "N_b", "P_K", "ab_loads"):
            value = getattr(case, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{case.case_id}: {name} must be a positive integer")
        cases[case.case_id] = case

    if cases.keys() != {name for pair in PAIRS for name in pair[:2]}:
        raise ValueError("step 01 requires exactly the six reference case IDs")
    for base, variant, field, dims, edge in PAIRS:
        a, b = cases[base], cases[variant]
        if a.parent_case_id is not None or b.parent_case_id != base:
            raise ValueError(f"invalid parent_case_id for {base}/{variant}")
        if (a.M, a.N, a.K) != dims or a.M_b != edge or a.N_b != edge:
            raise ValueError(f"{base}: invalid workload or block")
        if (a.P_K, a.strategy, a.ab_loads) != (1 if field == "P_K" else 2, "A", 1):
            raise ValueError(f"{base}: invalid control parameters")
        expected = dict(asdict(a), case_id=variant, parent_case_id=base)
        expected[field] = "B" if field == "strategy" else 2
        if asdict(b) != expected:
            raise ValueError(f"{variant}: only the specified change in {field} is allowed")
    return cfg, list(cases.values())
