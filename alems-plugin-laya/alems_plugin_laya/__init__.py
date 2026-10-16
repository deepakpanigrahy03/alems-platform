"""alems-plugin-laya: Laya as an A-LEMS decision service (decider laya_p)."""

from .client import LayaClient, LayaUnavailable
from .decider import LayaDecider, LayaDecision
from .template import TEMPLATE_VERSION, render

__all__ = ["LayaClient", "LayaUnavailable", "LayaDecider", "LayaDecision",
           "TEMPLATE_VERSION", "render"]
__version__ = "0.1.0"
