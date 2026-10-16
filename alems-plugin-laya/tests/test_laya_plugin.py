"""
Tests for alems-plugin-laya: client, decider, fallback. No GPU, no Laya.

A tiny local HTTP server stands in for laya-serve.
Run: pytest alems-plugin-laya/tests -q
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from alems_plugin_laya import LayaClient, LayaDecider, LayaUnavailable, render

STATE = {"cls": "tool_error", "point": "early", "attempt": 2,
         "error": "startEngine: Must press the brake fully.",
         "last_user": "Start the car.", "last_agent": "call startEngine({})"}


def serve(answer, delay=0.0):
    """Start a fake laya-serve returning P(yes) = answer(text)."""
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            time.sleep(delay)
            q = next(iter(body["questions"]))
            out = {"answers": {q: {"type": "noul", "noul": answer(body["state"])}}}
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_port


class Inner:
    """Analytical stand in: cost 10 for SR, 30 for FR; Beta p 0.7 and 1.0."""
    def decide(self, state, options):
        p = {"SR_warm": 0.7, "FR_warm": 1.0}
        c = {"SR_warm": 10.0, "FR_warm": 30.0}
        j = {k: c[k] / p[k] for k in p}
        return {"chosen": min(j, key=j.get), "J": j, "p": p}

    def update(self, outcome):
        self.last = outcome


def test_render_strips_notice_and_has_option():
    s = dict(STATE, error=STATE["error"] + "\n[notice] The previous step failed with an error and is being retried.")
    t = render("ear_recovery_success", s, "SR_warm")
    assert "option: SR,warm | attempt: 2" in t and "[notice]" not in t


def test_client_reads_probability():
    srv, url = serve(lambda text: 0.25)
    try:
        assert LayaClient(url).p_yes("ear_recovery_success", "x") == 0.25
    finally:
        srv.shutdown()


def test_client_timeout_raises():
    srv, url = serve(lambda text: 0.5, delay=0.5)
    try:
        with pytest.raises(LayaUnavailable):
            LayaClient(url, timeout_s=0.1).p_yes("ear_recovery_success", "x")
    finally:
        srv.shutdown()


def test_decider_switches_to_restart_when_resume_unlikely():
    # Beta prefers SR (10/0.7 = 14.3 < 30). Laya says resume is poisoned here.
    srv, url = serve(lambda text: 0.1 if "option: SR" in text else 0.99)
    try:
        d = LayaDecider(Inner(), LayaClient(url)).decide(STATE, ["SR_warm", "FR_warm"])
        assert d.chosen == "FR_warm" and d.fallback is None
        assert abs(d.J["SR_warm"] - 10.0 / 0.1) < 1e-6
    finally:
        srv.shutdown()


def test_decider_falls_back_when_server_down():
    d = LayaDecider(Inner(), LayaClient("http://127.0.0.1:9", timeout_s=0.2)).decide(
        STATE, ["SR_warm", "FR_warm"])
    assert d.chosen == "SR_warm" and d.fallback.startswith("analytical_beta")


def test_update_goes_to_inner():
    inner = Inner()
    LayaDecider(inner, LayaClient("http://127.0.0.1:9")).update({"pass": 1})
    assert inner.last == {"pass": 1}
