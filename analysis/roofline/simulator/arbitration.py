"""One arbiter per physical channel. Skip inactive masters, keep turn across grants."""


class Arbiter:
    def __init__(self, policy, priority, weights):
        if policy not in ("fixed", "RR", "WRR"):
            raise ValueError(policy)
        self.fixed = policy == "fixed"
        self.wheel = [s for s in priority for _ in range(weights[s] if policy == "WRR" else 1)]
        self.cursor = 0
        self.wait = {}
        self.maximum = 0
        self.contested = 0

    def grant(self, ready, t):
        if not ready:
            return None
        self.contested += len(ready) > 1
        for s in ready:
            self.wait.setdefault(s, t)
        for j in range(len(self.wheel)):
            i = (self.cursor + j) % len(self.wheel)
            s = self.wheel[i]
            if s in ready:
                if not self.fixed:
                    self.cursor = (i + 1) % len(self.wheel)
                self.maximum = max(self.maximum, t - self.wait.pop(s))
                return s
        raise ValueError("unknown source")
