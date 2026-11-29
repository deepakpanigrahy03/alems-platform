"""
Tests for the optional generation settings (calibration load): payload, time limit,
per-token timing with several sequences, the session-plan merge and the profile checks.
"""
import json

import pytest

from core.cli.cmd_thermal import check_generation
from core.execution.adapters import openai_compat
from core.execution.adapters.openai_compat import OpenAICompatAdapter
from core.execution.session_plan import apply_generation

PROVIDER = {"provider_id": "vllm_local", "base_url": "http://127.0.0.1:1", "type": "local"}
GEN = {"n": 4, "min_tokens": 100, "max_tokens": 100, "ignore_eos": True, "request_timeout_s": 360}


def _adapter(gen=None):
    model = {"model_id": "m", "max_tokens": 10, "is_local": True}
    if gen is not None:
        model["generation"] = dict(gen)
    return OpenAICompatAdapter(PROVIDER, model)


class _Resp(object):
    """Fake streamed reply: three content pieces, then a usage piece."""

    status_code = 200

    def __init__(self, completion_tokens):
        pieces = [{"choices": [{"index": i % 2, "delta": {"content": "w"}}]} for i in range(3)]
        pieces.append({"choices": [], "usage": {"completion_tokens": completion_tokens, "prompt_tokens": 2}})
        self.lines = [("data: " + json.dumps(p)).encode() for p in pieces] + [b"data: [DONE]"]

    def raise_for_status(self):
        return None

    def iter_lines(self):
        return iter(self.lines)


def _stream(monkeypatch, adapter, completion_tokens):
    seen = {}

    def fake_post(url, **kw):
        seen.update(kw)
        return _Resp(completion_tokens)

    monkeypatch.setattr(openai_compat.requests, "post", fake_post)
    adapter._http_call(adapter._build_payload("hi", 0.1))
    return seen


def test_payload_unchanged_without_generation():
    a = _adapter()
    assert a._build_payload("hi", 0.1) == {"model": "m", "messages": [{"role": "user", "content": "hi"}],
                                           "max_tokens": 10, "temperature": 0.1}
    assert a._timeout_s == 120


def test_payload_with_generation():
    p = _adapter(GEN)._build_payload("hi", 0.1)
    assert (p["n"], p["min_tokens"], p["ignore_eos"]) == (4, 100, True)
    assert "request_timeout_s" not in p


def test_timeout_follows_profile(monkeypatch):
    assert _stream(monkeypatch, _adapter(GEN), 400)["timeout"] == 360
    assert _stream(monkeypatch, _adapter(), 3)["timeout"] == 120


def test_token_timing_null_when_several_sequences(monkeypatch):
    a = _adapter(GEN)
    _stream(monkeypatch, a, 400)
    m = a._last_stream_metrics
    assert m["ttft_ms"] is not None
    assert m["tpot_ms"] is None and m["token_throughput"] is None


def test_token_timing_kept_for_one_sequence(monkeypatch):
    a = _adapter()
    _stream(monkeypatch, a, 3)
    assert a._last_stream_metrics["tpot_ms"] is not None


def test_apply_generation_absent_returns_same_object():
    cfg = {"max_tokens": 1024}
    assert apply_generation(cfg, {"plugin": "fixed_pause"}) is cfg
    assert apply_generation(cfg, None) is cfg


def test_apply_generation_copies():
    cfg = {"max_tokens": 1024}
    out = apply_generation(cfg, {"generation": GEN})
    assert out["max_tokens"] == 100 and out["generation"]["n"] == 4
    assert cfg == {"max_tokens": 1024}


def test_generation_reaches_linear_adapter():
    """The flat config path keeps the generation key up to the adapter (real provider config)."""
    from core.models_loader import get_model
    from core.execution.linear import LinearExecutor
    cfg = get_model("vllm_local", "Mistral-7B-Instruct-v0.3")
    if not cfg:
        pytest.skip("vllm_local Mistral-7B not configured on this machine")
    ex = LinearExecutor(apply_generation(dict(cfg), {"generation": GEN}))
    assert ex._adapter._generation["n"] == 4
    assert ex._adapter._build_payload("hi", 0.1)["max_tokens"] == 100


def _doc(gen, providers=("vllm_local",), plugin="calibration_steps", hold=300):
    plan = {"plugin": plugin, "params": {"hold_s": hold}}
    if gen is not None:
        plan["generation"] = gen
    return {"session_plan": plan, "providers": [{"name": p} for p in providers]}


def test_check_absent_and_valid():
    assert check_generation(_doc(None)) == []
    assert check_generation(_doc(GEN)) == []


def test_check_refuses_non_vllm():
    assert any("vLLM" in e for e in check_generation(_doc(GEN, providers=("llama_cpp",))))


def test_check_refuses_unknown_key_and_bad_types():
    errs = check_generation(_doc(dict(GEN, temperature=0.5, n=0)))
    assert any("unknown key temperature" in e for e in errs)
    assert any(".n must" in e for e in errs)


def test_check_calibration_needs_exact_length_and_long_timeout():
    errs = check_generation(_doc(dict(GEN, min_tokens=50, ignore_eos=False, request_timeout_s=300)))
    assert any("min_tokens equal" in e for e in errs)
    assert any("ignore_eos true" in e for e in errs)
    assert any("longer than hold_s" in e for e in errs)


def test_check_other_plans_do_not_need_exact_length():
    assert check_generation(_doc({"n": 2}, plugin="fixed_pause")) == []
