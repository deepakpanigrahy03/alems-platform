"""
HTTP client for laya-serve (POST /v1/systemone). Standard library only.

Wire contract laya_p_io 1.1.0 (R6 and R7, Oct 16):
1. The caller sends text already rendered by alems_plugin_bfcl.laya_text
   (this plugin never renders).
2. The served checkpoint is registered as "<decision>_<template_version>",
   e.g. "ear_recovery_success_v3", taken from the checkpoint's own meta.
   laya-serve echoes the model name in every reply, so the reply proves which
   template the answering checkpoint was trained on without changing Laya.
3. The client requests "<decision>_<expected template>" and accepts a reply
   only when its "model" equals that name; anything else raises
   LayaUnavailable with reason "template mismatch" (fail closed).
Any other failure (timeout, refused connection, bad answer) also raises
LayaUnavailable, with its own reason.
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
EXPECTED_TEMPLATE = "v3"


def model_name(decision: str, template_version: str) -> str:
    """Served model name: the decision plus the template its checkpoint learned."""
    return "%s_%s" % (decision, template_version)


class LayaUnavailable(RuntimeError):
    """laya-serve gave no usable answer; .reason says why (for the decision record)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__("%s: %s" % (reason, detail) if detail else reason)
        self.reason = reason


class LayaClient:
    """
    Args:
        base_url: server origin, e.g. http://127.0.0.1:8000
        timeout_s: per request limit (R6 rule: over 2 s falls back)
        template_version: template of the texts this caller renders
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8000", timeout_s: float = 2.0,
                 template_version: str = EXPECTED_TEMPLATE):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.template_version = template_version
        self.last_latency_ms: Optional[float] = None

    def body(self, decision: str, text: str) -> Dict[str, Any]:
        """Request body: rendered text, the one noul question, the versioned model name."""
        return {"state": text, "model": model_name(decision, self.template_version),
                "questions": {decision: {"type": "noul", "instructions": QUESTIONS[decision]}}}

    def p_yes(self, decision: str, text: str) -> float:
        """P(yes) for one rendered text; raises LayaUnavailable on any failure."""
        want = model_name(decision, self.template_version)
        req = urllib.request.Request(self.base_url + "/v1/systemone",
                                     data=json.dumps(self.body(decision, text)).encode(),
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                out = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            # laya-serve refuses an unknown model name: the checkpoint is not this template.
            raise LayaUnavailable("template mismatch" if e.code in (400, 404, 422) else "http error",
                                  "HTTP %d" % e.code) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise LayaUnavailable("unreachable", str(e)) from e
        except ValueError as e:
            raise LayaUnavailable("bad answer", str(e)) from e
        finally:
            self.last_latency_ms = (time.perf_counter() - t0) * 1000.0
        if out.get("model") != want:
            raise LayaUnavailable("template mismatch", "served %r, wanted %r" % (out.get("model"), want))
        try:
            p = float(out["answers"][decision]["noul"])
        except (KeyError, TypeError, ValueError) as e:
            raise LayaUnavailable("bad answer", str(e)) from e
        if not 0.0 <= p <= 1.0:
            raise LayaUnavailable("bad answer", "probability out of range: %r" % p)
        return p

    def healthy(self) -> bool:
        """True when GET /health answers 200 within the timeout."""
        try:
            with urllib.request.urlopen(self.base_url + "/health", timeout=self.timeout_s) as r:
                return r.status == 200
        except (urllib.error.URLError, TimeoutError, OSError):
            return False
