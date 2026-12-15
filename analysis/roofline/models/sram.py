"""Step 06. Payload and word-service bounds before any address placement."""

from dataclasses import dataclass
from fractions import Fraction
from math import ceil


@dataclass(frozen=True)
class SRAM:
    capacity_KiB: int
    banks: int
    word_bits: int
    port: str
    read_latency_cycles: int = 1
    byte_write_enable: bool = True

    def __post_init__(self):
        for value in (self.capacity_KiB, self.banks, self.word_bits, self.read_latency_cycles):
            if type(value) is not int or value <= 0:
                raise ValueError("positive integral dimensions and read latency required")
        if type(self.byte_write_enable) is not bool:
            raise ValueError("specify byte write support explicitly")
        if self.word_bits % 8 or self.capacity_B % (self.banks * self.word_B):
            raise ValueError("requires whole bytes and integral depth per equal bank")
        if self.port not in ("1RW", "1R1W") or (self.port == "1R1W" and self.banks != 1):
            raise ValueError("allowed ports are shared 1RW or single-bank 1R1W")

    @property
    def capacity_B(self):
        return self.capacity_KiB * 1024

    @property
    def word_B(self):
        return self.word_bits // 8

    @property
    def bank_B(self):
        return self.capacity_B // self.banks

    @property
    def depth_words(self):
        return self.bank_B // self.word_B

    @property
    def direction_peak(self):
        return self.banks * self.word_B

    @property
    def peak(self):
        return self.direction_peak * (1 if self.port == "1RW" else 2)

    @property
    def name(self):
        return f"{self.port}_n{self.banks}_w{self.word_bits}"

    def load(self, r, w):
        """Port-equivalent demand in bytes or words, in a single interval."""
        if min(r, w) < 0:
            raise ValueError("negative traffic")
        return r + w if self.port == "1RW" else max(r, w)

    def min_banks(self, read_rate, write_rate):
        """Theoretical count for this port type, before rounding to available choices."""
        return ceil(Fraction(self.load(read_rate, write_rate)) / self.word_B)

    def cycles(self, read_words, write_words):
        """Optimistic issue slots. No claim about data return, ordering or hazards."""
        if any(type(v) is not int or v < 0 for v in (read_words, write_words)):
            raise ValueError("word counts must be nonnegative integers")
        return (self.load(read_words, write_words) + self.banks - 1) // self.banks

    def service(self, read_B, write_B):
        """Ideal packing, independently in each direction, no addresses available."""
        if min(read_B, write_B) < 0:
            raise ValueError("negative payload")
        r, w = (ceil(Fraction(v) / self.word_B) for v in (read_B, write_B))
        return r, w, self.cycles(r, w)

    def access(self, offset_B, length_B, write):
        """A contiguous test request; only offset within a word matters. No bank map."""
        if any(type(v) is not int or v < 0 for v in (offset_B, length_B)):
            raise ValueError("invalid request")
        if not length_B:
            return 0, 0, 0
        width = self.word_B
        start = offset_B % width
        end = start + length_B
        touched = (end + width - 1) // width
        full = max(0, end // width - int(start != 0))
        partial = touched - full if write else 0
        reads = (0 if self.byte_write_enable else partial) if write else touched
        return reads, touched if write else 0, partial


def shared_organization(capacity_KiB, banks, word_bits):
    """Step 13 uses a single shared read/write port per independent bank."""
    org = SRAM(capacity_KiB, banks, word_bits, "1RW")
    if (banks, word_bits) not in {(2, 128), (4, 64), (4, 128), (8, 64), (8, 128), (4, 256)}:
        raise ValueError("not a step 13 organization")
    return org
