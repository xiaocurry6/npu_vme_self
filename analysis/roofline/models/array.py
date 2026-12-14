"""Ideal single-instruction outer-product issue model, GEMM plan §5.1."""

from dataclasses import dataclass
from fractions import Fraction
from math import prod

from models.tiling import Shape, Tiling


@dataclass(frozen=True)
class Work:
    mac: int
    cycles: int
    peak: int
    mn_idle: int
    k_idle: int

    @property
    def slots(self) -> int:
        return self.cycles * self.peak

    @property
    def p_shape(self) -> Fraction:
        return Fraction(self.mac, self.cycles)

    @property
    def u_mn(self) -> Fraction:
        return Fraction(self.slots - self.mn_idle, self.slots)

    @property
    def u_k(self) -> Fraction:
        # Conditional on valid output positions, so idle slots are never counted twice.
        return Fraction(self.mac, self.slots - self.mn_idle)

    @property
    def utilization(self) -> Fraction:
        return Fraction(self.mac, self.slots)

    def target(self, utilization_pct: int) -> tuple[Fraction, Fraction, bool]:
        """Return target MAC/cycle, unrounded cycle budget and shape-only feasibility."""
        if type(utilization_pct) is not int or not 0 < utilization_pct <= 100:
            raise ValueError("expected an integer percentage in (0, 100]")
        rate = Fraction(self.peak * utilization_pct, 100)
        return rate, self.mac / rate, self.p_shape >= rate


def instruction(shape: Shape, D: int, P_K: int) -> Work:
    """Charge each instruction separately, including its own partially active cycles."""
    tm, tn, tk = shape
    if any(type(x) is not int or x <= 0 for x in (tm, tn, tk, D, P_K)):
        raise ValueError("shape and array dimensions must be positive integers")
    panels = ((tm + D - 1) // D) * ((tn + D - 1) // D)
    steps = (tk + P_K - 1) // P_K
    mn_idle = (panels * D**2 - tm * tn) * steps * P_K
    k_idle = tm * tn * (steps * P_K - tk)
    return Work(prod(shape), panels * steps, D**2 * P_K, mn_idle, k_idle)


def analyze(tiling: Tiling, D: int, P_K: int) -> tuple[Work, dict[Shape, tuple[int, Work]]]:
    """Reduce exact counts before taking any ratios, for a layer or a single block."""
    groups = {s: (n, instruction(s, D, P_K)) for s, n in tiling.instructions().items()}
    mac = cycles = mn_idle = k_idle = 0
    for count, item in groups.values():
        mac += count * item.mac
        cycles += count * item.cycles
        mn_idle += count * item.mn_idle
        k_idle += count * item.k_idle
    total = Work(mac, cycles, D**2 * P_K, mn_idle, k_idle)
    if mac != tiling.M * tiling.N * tiling.K or mac + mn_idle + k_idle != total.slots:
        raise ArithmeticError("inconsistent MAC or slot totals")
    return total, groups
