"""Logical DDR payloads. Each epoch names one K segment, never a hardware cycle."""

from dataclasses import dataclass
from fractions import Fraction

from models.tiling import Tiling


@dataclass(frozen=True)
class Plan:
    tile: Tiling
    strategy: str = "A"
    order: str = "MN"
    keep: str = "none"
    input_B: int = 2
    output_B: int = 4

    def __post_init__(self):
        if self.order not in ("MN", "NM") or self.strategy not in ("A", "B", "C"):
            raise ValueError("unknown traversal or strategy")
        if self.strategy == "A" and self.tile.resident_tiles > 4:
            raise ValueError("strategy A exceeds four resident tiles")
        if self.keep != "none" and (self.strategy, self.order, self.keep) not in (
            ("A", "MN", "A"),
            ("A", "NM", "B"),
            ("C", "MN", "AB"),
        ):
            raise ValueError("retention requires adjacent users of the same panel")
        if self.input_B * self.tile.KMAX != 4 or self.output_B != 4:
            raise ValueError("expected 32-bit accumulation and corresponding input width")


def _chunks(size, limit):
    for start in range(0, size, limit):
        yield start, min(size - start, limit)


def _blocks(plan):
    t = plan.tile
    rows = list(_chunks(t.M, t.M_b))
    cols = list(_chunks(t.N, t.N_b))
    if plan.order == "MN":
        return [(i, j, m, n) for i, m in rows for j, n in cols]
    return [(i, j, m, n) for j, n in cols for i, m in rows]


def closed_form(plan: Plan) -> int:
    """§4.2 independent-block baseline, also used as a reference for other policies."""
    t = plan.tile
    nr, nc = (t.M + t.M_b - 1) // t.M_b, (t.N + t.N_b - 1) // t.N_b
    return plan.input_B * t.K * (t.M * nc + t.N * nr) + plan.output_B * t.M * t.N


def generate(plan: Plan) -> tuple[list[dict], list[dict]]:
    """Enumerate panel uses, one input event per miss and one final C per output block."""
    t = plan.tile
    moves, segments = [], []
    panels = {}
    # C groups cover at most 2x2 matrix tiles. B traverses its subgroups inside
    # each K segment, so its DMA unit is the entire input segment for the block.
    gm, gn = (2 * t.TE, 2 * t.TE) if plan.strategy == "C" else (t.M_b, t.N_b)
    for block, (i, j, m, n) in enumerate(_blocks(plan)):
        first = len(segments) + 1
        group = 0
        for di, rows in _chunks(m, gm):
            for dj, cols in _chunks(n, gn):
                for k0, depth in _chunks(t.K, t.K_b):
                    epoch = len(segments) + 1
                    step = dict(
                        scope="k_segment",
                        epoch=epoch,
                        block_id=block,
                        group_id=group,
                        m0=i + di,
                        n0=j + dj,
                        k0=k0,
                        m=rows,
                        n=cols,
                        k=depth,
                        mac=rows * cols * depth,
                    )
                    for tensor, start, width in (("A", i + di, rows), ("B", j + dj, cols)):
                        # A retained panel spans full K. In C, fetch the entire
                        # outer block width at the first use of each K slice.
                        retained = tensor in plan.keep
                        if retained:
                            start, width = (i, m) if tensor == "A" else (j, n)
                            owner = block if plan.strategy == "C" else start
                            allocation = f"{tensor}_panel_{owner}"
                        else:
                            allocation = f"{tensor}_seg_{epoch}"
                        key = (allocation, k0)
                        hit = key in panels
                        if not hit:
                            move = dict(
                                event_id=len(moves),
                                allocation_id=allocation,
                                block_id=block,
                                group_id=group,
                                scope="k_segment",
                                tensor=tensor,
                                direction="in",
                                charge_epoch=epoch,
                                first_epoch=epoch,
                                last_epoch=epoch,
                                row0=k0,
                                col0=start,
                                rows=depth,
                                cols=width,
                                payload_B=depth * width * plan.input_B,
                            )
                            panels[key] = move
                            moves.append(move)
                        move = panels[key]
                        move["last_epoch"] = epoch
                        step[f"event_{tensor}"] = move["event_id"]
                        step[f"hit_{tensor}"] = hit
                    step["allocation_C"] = f"C_block_{block}"
                    step["event_C"] = None
                    segments.append(step)
                group += 1
        # The C buffer is first written at the end of the first group, or at
        # the first segment for B. Only the completed block crosses DDR.
        segments[-1]["event_C"] = len(moves)
        first_write = first if plan.strategy == "B" else first + (t.K - 1) // t.K_b
        moves.append(
            dict(
                event_id=len(moves),
                allocation_id=f"C_block_{block}",
                block_id=block,
                group_id=None,
                scope="output_block",
                tensor="C",
                direction="out",
                charge_epoch=len(segments),
                first_epoch=first_write,
                last_epoch=len(segments),
                row0=i,
                col0=j,
                rows=m,
                cols=n,
                payload_B=m * n * plan.output_B,
            )
        )
    return moves, segments


def totals(moves: list[dict]) -> dict:
    a, b, c = (sum(x["payload_B"] for x in moves if x["tensor"] == name) for name in "ABC")
    return dict(dma_a_B=a, dma_b_B=b, dma_in_B=a + b, dma_out_B=c, dma_B=a + b + c)


def demand(traffic: dict, budget: Fraction) -> dict:
    """Average bidirectional DMA demand over exactly the supplied compute budget."""
    if budget <= 0:
        raise ValueError("budget must be positive")
    return {
        f"{name}_per_cycle": float(Fraction(traffic[name], budget))
        for name in ("dma_in_B", "dma_out_B", "dma_B")
    }
