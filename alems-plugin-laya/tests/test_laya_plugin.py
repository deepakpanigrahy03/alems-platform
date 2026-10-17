"""
Tests for alems-plugin-laya client (laya_p_io 1.1.0). No GPU, no Laya.
A tiny local HTTP server stands in for laya-serve.
Run: pytest alems-plugin-laya/tests -q
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from alems_plugin_laya import LayaClient, LayaUnavailable, model_name


def serve(registered, p=0.25, delay=0.0, echo=None):
    """Fake laya-serve holding one model name; 400 for any other name."""
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            time.sleep(delay)
            if body.get("model") != registered:
                self.send_response(400)
                self.end_headers()
                return
            q = next(iter(body["questions"]))
            data = json.dumps({"model": echo or registered,
                               "answers": {q: {"type": "noul", "noul": p}}}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_port


def test_model_name():
    assert model_name("ear_recovery_success", "v3") == "ear_recovery_success_v3"


def test_reads_probability_from_v3_checkpoint():
    srv, url = serve("ear_recovery_success_v3")
    try:
        assert LayaClient(url).p_yes("ear_recovery_success", "x") == 0.25
    finally:
        srv.shutdown()


def test_v2_checkpoint_fails_closed():
    srv, url = serve("ear_recovery_success_v2")
    try:
        with pytest.raises(LayaUnavailable) as e:
            LayaClient(url).p_yes("ear_recovery_success", "x")
        assert e.value.reason == "template mismatch"
    finally:
        srv.shutdown()


def test_wrong_echo_fails_closed():
    srv, url = serve("ear_recovery_success_v3", echo="ear_recovery_success_v2")
    try:
        with pytest.raises(LayaUnavailable) as e:
            LayaClient(url).p_yes("ear_recovery_success", "x")
        assert e.value.reason == "template mismatch"
    finally:
        srv.shutdown()


def test_timeout_and_down():
    srv, url = serve("ear_recovery_success_v3", delay=0.5)
    try:
        with pytest.raises(LayaUnavailable) as e:
            LayaClient(url, timeout_s=0.1).p_yes("ear_recovery_success", "x")
        assert e.value.reason == "unreachable"
    finally:
        srv.shutdown()
    with pytest.raises(LayaUnavailable) as e:
        LayaClient("http://127.0.0.1:9", timeout_s=0.2).p_yes("ear_recovery_success", "x")
    assert e.value.reason == "unreachable"
