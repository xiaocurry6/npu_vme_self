"""Physical data channels in bytes. Control and address channels are separate."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Fabric:
    topology: str
    dma: int
    ddr: int
    controller: int

    def __post_init__(self):
        if self.topology not in ("T1", "T2", "T3") or min(self.controller, self.dma, self.ddr) <= 0:
            raise ValueError("fabric")

    @property
    def xbar(self):
        return 32 if self.topology == "T2" else 16

    @property
    def widths(self):
        return dict(
            cpu=8,
            system=16,
            external=self.dma,
            local=self.dma,
            ddr_target=self.xbar if self.topology != "T3" else self.ddr,
            memory=min(self.ddr, self.controller),
            spm=self.xbar,
            private=self.dma,
        )

    def route(self, src, target, rw):
        if src not in ("cpu", "dma", "vlsu") or rw not in ("R", "W"):
            raise ValueError("source/direction")
        if target in ("DMA_CFG", "peripheral") and src != "dma":
            return (("cpu",) if src == "cpu" else ()) + ("system", "control")
        if target not in ("DDR", "SPM"):
            raise ValueError("target")
        path = []
        if src == "dma":
            path.append("external" if target == "DDR" else "local")
        else:
            if src == "cpu":
                path.append("cpu")
            path.append("system")
        if target == "DDR":
            path += ["ddr_target", "memory"]
        else:
            path.append("private" if self.topology == "T3" and src == "dma" else "spm")
        return tuple(path if rw == "W" else reversed(path))

    def describe(self):
        w = self.widths
        paths = {}
        for src, target in [
            ("dma", "DDR"),
            ("dma", "SPM"),
            ("cpu", "DDR"),
            ("vlsu", "DDR"),
            ("vlsu", "SPM"),
        ]:
            path = self.route(src, target, "W")
            paths[f"{src}_{target}"] = ">".join(f"{k}:{w[k]}" for k in path)
        d = min(w[k] for dest in ("DDR", "SPM") for k in self.route("dma", dest, "W"))
        return dict(
            xbar_bit=8 * self.xbar,
            system_bit=128,
            vlsu_bit=128,
            dma_spm_bit=self.dma * 8,
            dma_direction_roof=d,
            dma_path_roof=min(2 * d, w["memory"]),
            vlsu_path_roof=16,
            **paths,
        )
