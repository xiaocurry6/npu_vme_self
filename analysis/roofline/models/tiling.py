"""Zvt 32-bit accumulator view. Split at SPM boundaries before instruction limits."""

from collections import Counter
from dataclasses import dataclass
from itertools import product
from math import prod

Shape = tuple[int, int, int]


def _sizes(length: int, limit: int) -> dict[int, int]:
    full, tail = divmod(length, limit)
    counts = {limit: full} if full else {}
    if tail:
        counts[tail] = 1
    return counts


def _axis(length: int, block: int, limit: int) -> Counter[int]:
    # A short instruction at an internal block end cannot absorb the next block.
    counts = Counter()
    for size, blocks in _sizes(length, block).items():
        for extent, repeats in _sizes(size, limit).items():
            counts[extent] += blocks * repeats
    return counts


@dataclass(frozen=True)
class Tiling:
    M: int
    N: int
    K: int
    M_b: int
    N_b: int
    K_b: int
    TE: int
    KMAX: int
    VLEN_bit: int

    def __post_init__(self):
        for name, value in vars(self).items():
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.KMAX not in (1, 2, 4):
            raise ValueError("expected KMAX = 32/SEW for 32-bit accumulation")
        if self.VLEN_bit < 32 or self.VLEN_bit & (self.VLEN_bit - 1):
            raise ValueError("VLEN must be a power of two >= 32")
        if self.TE & (self.TE - 1) or not 4 <= self.TE <= min(self.VLEN_bit // 4, 8192):
            raise ValueError("invalid TE for VLEN")

    @property
    def lmul(self) -> int:
        # TWIDEN = KMAX in this view. Each operand has eight registers.
        elements = self.VLEN_bit // (32 // self.KMAX)
        return min(8 // self.KMAX, (self.TE + elements - 1) // elements)

    @property
    def resident_tiles(self) -> int:
        """Number of 32-bit tiles required by a whole output block under strategy A."""
        return prod(
            (min(n, b) + self.TE - 1) // self.TE
            for n, b in ((self.M, self.M_b), (self.N, self.N_b))
        )

    def instructions(self) -> Counter[Shape]:
        """Return (tm, tn, tk) multiplicities without materializing the instruction stream."""
        m = _axis(self.M, self.M_b, self.TE)
        n = _axis(self.N, self.N_b, self.TE)
        k = _axis(self.K, self.K_b, self.KMAX)
        return Counter({(i, j, t): m[i] * n[j] * k[t] for i, j, t in product(m, n, k)})


def resident_registers(tile, strategy, register_count=32):
    """Allocate disjoint LMUL=1 operand rows with the Zvt 8/KMAX stride."""
    rows, cols = ((x + tile.TE - 1) // tile.TE for x in (tile.M_b, tile.N_b))
    if strategy != "A":
        rows, cols = min(2, rows), min(2, cols)
    if rows * cols > 4:
        raise ValueError("residency")
    stride = 8 // tile.KMAX
    bases = [x for x in range(8, register_count) if x % 8 < stride][: rows + cols]
    regs = {b + i * stride for b in bases for i in range(tile.KMAX)}
    if tile.lmul != 1 or len(regs) != (rows + cols) * tile.KMAX or max(regs) >= register_count:
        raise ValueError("registers")
    return [rows, cols], bases
