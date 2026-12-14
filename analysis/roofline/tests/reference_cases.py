"""Independent element counts. No tiling, traffic or timing model dependencies."""

from collections import Counter
from decimal import Decimal
from itertools import product

from models.config import Case


def enumerate_segments(case: Case) -> list[dict]:
    """One row per K segment of one output block. Count every logical element."""
    rows = range(case.M_b)
    cols = range(case.N_b)
    segments = []
    for start in range(0, case.K, case.K_b):
        # All six cases have full K segments, as checked by load_config.
        ks = range(start, start + case.K_b)
        # Keep absent C transfers as explicit zeros in the raw CSV.
        counts = Counter(
            mac=0,
            dma_a_B=0,
            dma_b_B=0,
            load_a_B=0,
            load_b_B=0,
            partial_read_B=0,
            partial_write_B=0,
            final_write_B=0,
            dma_out_B=0,
        )
        for k in ks:
            for i in rows:
                counts["dma_a_B"] += case.input_B
                for _ in range(case.ab_loads):
                    counts["load_a_B"] += case.input_B
            for j in cols:
                counts["dma_b_B"] += case.input_B
                for _ in range(case.ab_loads):
                    counts["load_b_B"] += case.input_B
            for i, j in product(rows, cols):
                counts["mac"] += 1

        for i, j in product(rows, cols):
            if case.strategy == "B" and start:
                counts["partial_read_B"] += case.output_B
            if ks.stop == case.K:
                counts["final_write_B"] += case.output_B
                counts["dma_out_B"] += case.output_B
            elif case.strategy == "B":
                counts["partial_write_B"] += case.output_B

        segments.append(
            dict(case_id=case.case_id, scope="k_segment", k_start=start, k_stop=ks.stop, **counts)
        )
    return segments


def summarize(case: Case, segments: list[dict]) -> dict:
    """Reduce enumerated payloads. Rates use the target budget, never simulated time."""

    def total(field):
        return sum(s[field] for s in segments)

    # Count peak slots independently of the MAC count for the workload.
    peak = sum(1 for _ in product(range(case.D), range(case.D), range(case.P_K)))
    target = Decimal(peak) * case.utilization_pct / 100
    mac = total("mac")
    budget = mac / target
    incoming = total("dma_a_B") + total("dma_b_B")
    outgoing = total("dma_out_B")
    inputs = total("load_a_B") + total("load_b_B")
    restore, spill = total("partial_read_B"), total("partial_write_B")
    final = total("final_write_B")
    loads, stores = inputs + restore, spill + final
    reads, writes = loads + outgoing, incoming + stores

    # Reserve both copies even for a one-segment block. Reuse C for partials.
    reserved = case.extra_B
    for field, copies in (
        ("dma_a_B", case.copies_A),
        ("dma_b_B", case.copies_B),
        ("final_write_B", case.copies_C),
    ):
        reserved += copies * max(s[field] for s in segments)

    return dict(
        segments=len(segments),
        mac=mac,
        peak_mac_per_cycle=peak,
        target_mac_per_cycle=target,
        budget_cycles=budget,
        dma_in_B=incoming,
        dma_out_B=outgoing,
        dma_B=incoming + outgoing,
        ab_load_B=inputs,
        partial_read_B=restore,
        partial_write_B=spill,
        final_write_B=final,
        ara_load_B=loads,
        ara_store_B=stores,
        spm_read_B=reads,
        spm_write_B=writes,
        spm_total_B=reads + writes,
        spm_reserved_B=reserved,
        dma_B_per_cycle=(incoming + outgoing) / budget,
        spm_read_B_per_cycle=reads / budget,
        spm_write_B_per_cycle=writes / budget,
        spm_total_B_per_cycle=(reads + writes) / budget,
    )
