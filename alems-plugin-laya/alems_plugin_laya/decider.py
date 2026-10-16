"""
laya_p decider (R6 Addendum A, implementation 3).

Wraps the analytical decider. The analytical decider gives, per option,
J = C / p with C the measured energy cost and p the class level Beta mean.
laya_p keeps C and replaces p with Laya's calibrated estimate for this
specific failure, then picks the option with the lowest J.

Rules kept (R6 Addendum A, section 3):
1. Decides before the next attempt, from the failure state only; never
   reads checker output of the current goal.
2. Any Laya failure (timeout over 2 s, server down, bad answer) returns the
   analytical decision unchanged, marked as a fallback.
3. Latency of the Laya calls is reported with every decision.

The inner decider and the R6 types are not imported here: inner is any
object with decide(state, options) and update(outcome), and its decision
is read field by field (chosen, J, p as mappings keyed by option name).
R6 owns the exact types and adapts at the seam.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .client import LayaClient, LayaUnavailable
from .template import get, render

EPS = 1e-6


def scaled(p: float, t: float) -> float:
    """Our temperature on top of laya-serve's output: sigmoid(logit(p) / t)."""
    import math
    p = min(1 - EPS, max(EPS, p))
    return 1.0 / (1.0 + math.exp(-math.log(p / (1 - p)) / t))


def option_name(option: Any) -> str:
    """Stable key for an option: its name, or depth_cache."""
    if isinstance(option, str):
        return option
    name = get(option, "name")
    return name if name else "%s_%s" % (get(option, "depth"), get(option, "cache"))


@dataclass
class LayaDecision:
    """What laya_p returns; field names follow R6 Addendum A, section 1."""
    chosen: str
    J: Dict[str, float]
    p: Dict[str, float]
    decider: str = "laya_p"
    latency_ms: float = 0.0
    fallback: Optional[str] = None
    p_beta: Dict[str, float] = field(default_factory=dict)


class LayaDecider:
    """
    Args:
        inner: the analytical decider (analytical_beta)
        client: LayaClient pointing at laya-serve
        decision: Laya decision name
        temperature: from the training run's calibration.json
        min_p: floor on p so J stays finite
    """

    name = "laya_p"

    def __init__(self, inner: Any, client: LayaClient, decision: str = "ear_recovery_success",
                 temperature: float = 1.0, min_p: float = 0.01):
        self.inner = inner
        self.client = client
        self.decision = decision
        self.temperature = temperature
        self.min_p = min_p

    def decide(self, state: Any, options: List[Any]) -> LayaDecision:
        """Analytical cost, Laya success probability, lowest J wins."""
        base = self.inner.decide(state, options)
        j_beta, p_beta = dict(get(base, "J")), dict(get(base, "p"))
        t0 = time.perf_counter()
        p_laya: Dict[str, float] = {}
        try:
            for o in options:
                key = option_name(o)
                raw = self.client.p_yes(self.decision, render(self.decision, state, o))
                p_laya[key] = max(self.min_p, scaled(raw, self.temperature))
        except LayaUnavailable as e:
            return LayaDecision(chosen=get(base, "chosen"), J=j_beta, p=p_beta,
                                latency_ms=(time.perf_counter() - t0) * 1000.0,
                                fallback="analytical_beta: %s" % e, p_beta=p_beta)
        # C = J * p from the analytical decider; only p changes.
        j_laya = {k: j_beta[k] * p_beta[k] / p_laya[k] for k in p_laya}
        chosen = min(j_laya, key=j_laya.get)
        return LayaDecision(chosen=chosen, J=j_laya, p=p_laya,
                            latency_ms=(time.perf_counter() - t0) * 1000.0, p_beta=p_beta)

    def update(self, outcome: Any) -> None:
        """Outer loop learning stays with the analytical decider (R5 6.6)."""
        self.inner.update(outcome)
