"""Separate the array input, VRF reads and Ara vector-memory payloads."""

from math import ceil


def register_groups(shape, rtl, assumptions):
    """One tk slice across the resident 2x2 tiles. Zvt FP16 row spacing = 8/KMAX."""
    tm, tn, tk = shape
    bases = assumptions["source_bases"]
    if len(bases) != sum(assumptions["group_tiles"]) or tk > 2:
        raise ValueError("unexpected register grouping")
    regs = [b + j * 4 for b in bases for j in range(tk)]
    if (
        any(b % 8 >= 4 or b < 0 for b in bases)
        or max(regs) >= rtl["vrf_registers"]
        or len(regs) != len(set(regs))
        or max(tm, tn) * 16 > rtl["VLEN_bit"]
    ):
        raise ValueError("invalid or overlapping FP16 LMUL=1 register groups")
    return regs


def instruction(shape, d, pk, s, stripe):
    """Per-instruction bytes. Independently round each vector slice to lane words."""
    tm, tn, tk = shape

    def read(length):
        return ceil(length * s / stripe) * stripe

    def sliced(length):
        return sum(read(min(d, length - start)) for start in range(0, length, d))

    m, n = ceil(tm / d), ceil(tn / d)
    local = s * tk * (tm + tn)
    broadcast = s * tk * (tm * n + tn * m)
    return dict(
        local_B=local,
        broadcast_B=broadcast,
        local_word_B=tk * (read(tm) + read(tn)),
        broadcast_word_B=tk * (sliced(tm) * n + sliced(tn) * m),
        array_peak_B_per_cycle=2 * d * pk * s,
        array_active_peak_B_per_cycle=(min(d, tm) + min(d, tn)) * min(pk, tk) * s,
    )


def feed(groups, d, pk, s, budget, mode, rtl):
    """Groups maps (tm,tn,tk) to instruction counts. All volumes include both inputs."""
    if mode not in ("local", "broadcast"):
        raise ValueError(mode)
    stripe = rtl["NrLanes"] * rtl["ELEN_bit"] // 8
    values = [(count, instruction(shape, d, pk, s, stripe)) for shape, count in groups.items()]

    def volume(field):
        return sum(count * v[field] for count, v in values)

    read = volume(mode + "_B")
    words = volume(mode + "_word_B")
    return dict(
        vrf_read_B=read,
        vrf_read_B_per_cycle=read / budget,
        vrf_word_read_B=words,
        vrf_word_read_B_per_cycle=words / budget,
        local_stage_B=max(v["local_B"] for _, v in values) if mode == "local" else 0,
        array_input_B=volume("broadcast_B"),
        array_input_B_per_cycle=volume("broadcast_B") / budget,
        array_peak_B_per_cycle=max(v["array_peak_B_per_cycle"] for _, v in values),
        array_active_peak_B_per_cycle=max(v["array_active_peak_B_per_cycle"] for _, v in values),
    )


def pressure(q, budget, rtl):
    port = rtl["port_bit"] // 8
    load = q["ara_load_B"] / budget
    store = q["ara_store_B"] / budget
    return dict(
        ara_load_B_per_cycle=load,
        ara_store_B_per_cycle=store,
        ara_load_over_port=load > port,
        ara_store_over_port=store > port,
        ara_serial_over_port=load + store > port,
        vrf_input_write_B=q["ab_load_B"],
        vrf_input_write_B_per_cycle=q["ab_load_B"] / budget,
    )


def beat_payloads(offset, length, port, page, limit, store=False):
    """Unit-stride, naturally aligned elements, vstart=0. Each tuple is one burst."""
    if length <= 0 or offset < 0 or min(port, page, limit) <= 0:
        raise ValueError("invalid access")
    width = min(port, offset & -offset) if store and offset % port else port
    while length:
        beats = []
        while length and len(beats) < limit:
            count = min(length, width - offset % width, page - offset % page)
            length -= count
            offset += count
            beats.append(count)
            if offset % page == 0:
                break
        yield tuple(beats)


def vector_counts(event, case, rtl):
    """FP16 LMUL=1 rows for A/B, analogous TE-wide tile rows for C.

    For this aligned trace, page splits may change burst counts but not beat counts.
    """
    if event["source"] != "Ara":
        return dict(ara_vector_B=None, ara_vectors=None, ara_ideal_beats=None)
    port = rtl["port_bit"] // 8
    size = int(case["output_B"] if event["tensor"] == "C" else case["input_B"])
    vector = min(int(case["TE"]) * size, event["row_B"])
    if (
        event["offset_B"] % port
        or event["row_stride_B"] % port
        or vector % port
        or event["row_B"] % vector
    ):
        raise ValueError("step 04 assumes aligned, whole TE rows")
    vectors = event["length_B"] // vector
    beats = sum(
        len(b)
        for b in beat_payloads(
            0, vector, port, rtl["page_B"], rtl["max_beats"], store=event["direction"] == "W"
        )
    )
    return dict(ara_vector_B=vector, ara_vectors=vectors, ara_ideal_beats=beats * vectors)


def link(width_bit, request_B, *, efficiency_pct=None, effective_B_per_cycle=None):
    """One independent payload channel. Requests may span several physical beats."""
    if (
        type(width_bit) is not int
        or width_bit <= 0
        or width_bit % 8
        or type(request_B) is not int
        or request_B <= 0
    ):
        raise ValueError("positive byte-aligned link and request required")
    if (efficiency_pct is None) == (effective_B_per_cycle is None):
        raise ValueError("choose efficiency or direct bandwidth")
    raw = width_bit // 8
    effective = (
        raw * efficiency_pct / 100 if efficiency_pct is not None else effective_B_per_cycle
    )
    if not 0 < effective <= raw:
        raise ValueError("invalid effective rate")
    return dict(
        width_bit=width_bit,
        request_B=request_B,
        raw=raw,
        effective=effective,
        efficiency_pct=efficiency_pct if efficiency_pct is not None else effective * 100 / raw,
    )
