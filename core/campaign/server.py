"""
Serving-engine actions for campaign server steps, kept apart from the read-only checks.

Actions: start, drain(timeout), stop, verify(model), recover(policy). Every action is
journalled by the runner before it happens. Rules:
  - a switch drains in-flight requests first; if draining fails the campaign stops (never a forced switch);
  - shutdown is graceful only, never abort mode;
  - recover() restarts the server only when the campaign file sets server_recovery; with no policy,
    or when recovery fails, the campaign stops (it never waits for a dead server).

HttpServerProbe reads the OpenAI-compatible endpoints that vLLM and llama.cpp server both
expose (/v1/models, /health, /metrics). Engine start and stop live on lifecycle objects;
NoLifecycle refuses them with a clear reason until an engine provides its own.
"""
import json
import re
import time
import urllib.request
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, Optional, Tuple

# Prometheus names for requests in flight, per engine.
RUNNING_METRICS = ("vllm:num_requests_running", "llamacpp:requests_processing")


class HttpServerProbe(object):
    """Read-only HTTP probe of one serving endpoint."""

    def __init__(self, base_url, timeout_s=5.0):
        # type: (str, float) -> None
        self.base, self.timeout_s = base_url.rstrip("/"), timeout_s

    def _get(self, path):
        # type: (str) -> Tuple[int, str]
        with urllib.request.urlopen(self.base + path, timeout=self.timeout_s) as r:
            return r.status, r.read().decode("utf-8", "replace")

    def answers(self, model):
        # type: (Optional[str]) -> Tuple[bool, Dict[str, Any]]
        """(the expected model is listed by /v1/models, raw facts)."""
        try:
            code, body = self._get("/v1/models")
            ids = [m.get("id") for m in json.loads(body).get("data", [])]
        except Exception as e:
            return False, {"error": str(e)}
        return (code == 200 and (model is None or model in ids)), {"models": ids, "http": code}

    def reachable(self):
        # type: () -> Optional[bool]
        """46.31: False when nothing listens (connection refused), True when the server answers, None if unknown."""
        import urllib.error
        try:
            self._get("/v1/models")
            return True
        except urllib.error.HTTPError:
            return True                      # something answers, even with an error code
        except urllib.error.URLError as e:
            return False if isinstance(e.reason, ConnectionRefusedError) else None
        except ConnectionRefusedError:
            return False
        except Exception:
            return None

    def running_requests(self):
        # type: () -> Optional[int]
        """Requests in flight from /metrics, or None when the engine does not publish them."""
        try:
            _, text = self._get("/metrics")
        except Exception:
            return None
        total, seen = 0.0, False
        for name in RUNNING_METRICS:
            for m in re.finditer(r"^%s(?:\{[^}]*\})?\s+([0-9.eE+-]+)" % re.escape(name), text, re.M):
                total, seen = total + float(m.group(1)), True
        return int(total) if seen else None


class ServerLifecycle(ABC):
    """Server actions the runner may take."""

    @abstractmethod
    def start(self, engine, model, settings):
        # type: (str, str, Optional[str]) -> Tuple[bool, str]
        """Start the engine with the model; (ok, detail)."""

    @abstractmethod
    def stop(self):
        # type: () -> Tuple[bool, str]
        """Graceful shutdown only; (ok, detail)."""

    def __init__(self, probe, sleep=time.sleep, clock=time.monotonic):
        # type: (Any, Callable[[float], None], Callable[[], float]) -> None
        self.probe, self.sleep, self.clock = probe, sleep, clock

    def verify(self, model):
        # type: (str) -> Tuple[bool, Dict[str, Any]]
        """The expected model answers."""
        return self.probe.answers(model)

    def drain(self, timeout_s):
        # type: (float) -> Tuple[bool, str]
        """Wait until no request is in flight; fails if the count is unknown or the time runs out."""
        deadline = self.clock() + timeout_s
        while self.clock() < deadline:
            n = self.probe.running_requests()
            if n is None:
                if getattr(self.probe, "reachable", lambda: None)() is False:      # 46.31
                    return False, ("no server is running at the endpoint; start it before the campaign "
                                   "(serve_llm.sh start), campaigns do not start servers")
                return False, "engine does not publish requests in flight; cannot drain safely"
            if n == 0:
                return True, "drained"
            self.sleep(2.0)
        return False, "requests still in flight after %.0f s" % timeout_s

    def recover(self, policy, engine, model, settings):
        # type: (Optional[Dict[str, Any]], str, str, Optional[str]) -> Tuple[bool, str]
        """Alive with the right model: done. Else restart only under an explicit policy."""
        ok, raw = self.verify(model)
        if ok:
            return True, "server alive with %s" % model
        if not policy or not policy.get("restart"):
            return False, "server not answering and no server_recovery policy: campaign stops (%s)" % raw
        for i in range(int(policy.get("attempts", 1))):
            started, detail = self.start(engine, model, settings)
            if started and self.verify(model)[0]:
                return True, "recovered on attempt %d" % (i + 1)
        return False, "server recovery failed after %s attempts" % policy.get("attempts", 1)


class NoLifecycle(ServerLifecycle):
    """Verify and drain work; start and stop are refused until the engine provides them."""

    def start(self, engine, model, settings):
        return False, "engine %s has no start action for campaigns yet" % engine

    def stop(self):
        return False, "no stop action for campaigns yet"
