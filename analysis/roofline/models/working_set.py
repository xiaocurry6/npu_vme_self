"""Logical SPM lifetimes and compact working set. No bank or cycle model."""

from collections import Counter, defaultdict


def working_set(
    moves: list[dict], copies: tuple[int, int, int] = (2, 2, 2)
) -> tuple[list[dict], dict]:
    """Assign slots in first-use order. Liveness uses half-open segment epochs."""
    if copies not in ((1, 1, 1), (2, 2, 1), (2, 2, 2)):
        raise ValueError("unsupported copy counts")
    counts = dict(zip("ABC", copies))
    grouped = defaultdict(list)
    outputs = []
    for move in moves:
        grouped[move["allocation_id"]].append(move)
        if move["tensor"] == "C":
            outputs.append(move)
    # Drain the previous block through the next block's final epoch.
    # The last result gets a separate drain epoch.
    release = {a["allocation_id"]: b["last_epoch"] + 1 for a, b in zip(outputs, outputs[1:])}
    release[outputs[-1]["allocation_id"]] = outputs[-1]["last_epoch"] + 2

    rows = []
    sizes, index = Counter(), Counter()
    previous = {}
    for allocation, events in grouped.items():
        x = events[0]
        tensor = x["tensor"]
        first = x["first_epoch"]
        last = max(e["last_epoch"] for e in events)
        begin, end = first, last + 1
        if tensor == "C":
            if counts[tensor] == 2:
                end = release[allocation]
        elif counts[tensor] == 2:
            begin -= 1  # reserve space for the next input before last use of the current one
        slot = f"{tensor}{index[tensor] % counts[tensor]}"
        index[tensor] += 1
        prior = previous.get(slot)
        if prior and prior["release_epoch"] > begin:
            raise ValueError(f"overlapping uses of {slot}")
        size = sum(e["payload_B"] for e in events)
        sizes[tensor] = max(sizes[tensor], size)
        row = dict(
            scope="allocation",
            allocation_id=allocation,
            tensor=tensor,
            slot=slot,
            previous_allocation_id=prior["allocation_id"] if prior else "",
            first_block_id=x["block_id"],
            alloc_epoch=begin,
            first_use_epoch=first,
            last_use_epoch=last,
            release_epoch=end,
            valid_B=size,
            rows=sum(e["rows"] for e in events),
            cols=x["cols"],
            row_stride_B=x["payload_B"] // x["rows"],
        )
        previous[slot] = row
        rows.append(row)

    # Each physical copy reserves the largest extent, even when a tail uses less.
    changes = Counter()
    for r in rows:
        r["slot_B"] = sizes[r["tensor"]]
        changes[r["alloc_epoch"]] += r["slot_B"]
        changes[r["release_epoch"]] -= r["slot_B"]
    live = peak = 0
    peak_epoch = None
    for epoch in sorted(changes):
        live += changes[epoch]
        if live > peak:
            peak, peak_epoch = live, epoch
    reserved = sum(counts[k] * sizes[k] for k in "ABC")
    if live or peak > reserved:
        raise ArithmeticError("inconsistent SPM allocation accounting")
    return rows, dict(
        slot_A_B=sizes["A"],
        slot_B_B=sizes["B"],
        slot_C_B=sizes["C"],
        spm_reserved_B=reserved,
        spm_peak_B=peak,
        peak_epoch=peak_epoch,
    )


def block_allocations(plan, copies):
    """Three output blocks cover a double-buffer wrap. Return physical slot reuse."""
    from dataclasses import replace
    from models.dma import generate

    t = plan.tile
    moves, _ = generate(replace(plan, tile=replace(t, N=3 * t.N)))
    return working_set(moves, tuple(copies))
