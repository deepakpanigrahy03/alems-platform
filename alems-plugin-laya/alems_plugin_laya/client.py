"""
HTTP client for laya-serve (POST /v1/systemone). Standard library only.

One call returns P(yes) for one decision about one text. Any failure
(timeout, connection refused, bad answer) raises LayaUnavailable, so the
caller can fall back without guessing what went wrong.
"""

import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

QUESTIONS = {
    "ear_recovery_success": ("Will this recovery attempt complete the user's task "
                             "correctly, given the failure and the chosen option?"),
}


class LayaUnavailable(RuntimeError):
    """laya-serve did not give a usable answer in time."""


class LayaClient:
    """
    Minimal laya-serve client.

    Args:
        base_url: server origin, e.g. http://127.0.0.1:8000
        timeout_s: per request limit (R6 rule 3: over 2 s falls back)
        model: optional checkpoint name sent with the request, so one
            server can hold several decision checkpoints (spec 1.1)
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8000", timeout_s: float = 2.0,
                 model: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.model = model
        self.last_latency_ms: Optional[float] = None

    def body(self, decision: str, text: str) -> Dict[str, Any]:
        """Request body: state plus the one noul question of this decision."""
        b: Dict[str, Any] = {"state": text, "questions": {
            decision: {"type": "noul", "instructions": QUESTIONS[decision]}}}
        if self.model:
            b["model"] = self.model
        return b

    def p_yes(self, decision: str, text: str) -> float:
        """P(yes) from laya-serve; raises LayaUnavailable on any failure."""
        data = json.dumps(self.body(decision, text)).encode()
        req = urllib.request.Request(self.base_url + "/v1/systemone", data=data,
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                out = json.loads(resp.read())
            p = float(out["answers"][decision]["noul"])
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as e:
            raise LayaUnavailable(str(e)) from e
        finally:
            self.last_latency_ms = (time.perf_counter() - t0) * 1000.0
        if not 0.0 <= p <= 1.0:
            raise LayaUnavailable("probability out of range: %r" % p)
        return p

    def healthy(self) -> bool:
        """True when GET /health answers 200 within the timeout."""
        try:
            with urllib.request.urlopen(self.base_url + "/health", timeout=self.timeout_s) as r:
                return r.status == 200
        except (urllib.error.URLError, TimeoutError, OSError):
            return False
