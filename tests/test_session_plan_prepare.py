"""Session plans attach a recovery prepare hook (BFCL) only when the profile's session_plan names one."""
import sys
import types

import pytest

from core.execution import session_plan as SP


class FakeEx(object):
    pass


def _fake_sr(monkeypatch, calls):
    mod = types.ModuleType("core.execution.scheduled_runner")
    mod.GROUP_PREPARE = "alems.harness.prepare"

    def load_plugin(group, name):
        calls.append(("load", group, name))
        return lambda ex, base_url, policy, **kw: ("hook", base_url, policy, sorted(kw))

    mod.load_plugin = load_plugin
    mod._cache_reset_path = lambda provider: None
    mod.vllm_metrics = types.SimpleNamespace(read=lambda *a, **k: {})
    monkeypatch.setitem(sys.modules, "core.execution.scheduled_runner", mod)


def test_no_prepare_leaves_executors_unchanged(monkeypatch):
    calls = []
    _fake_sr(monkeypatch, calls)
    ex = {"linear": FakeEx(), "agentic": FakeEx()}
    assert SP.attach_prepare(ex, {"base_url": "http://x"}, "vllm_local", {"plugin": "back_to_back"}, "t") is None
    assert SP.attach_prepare(ex, {}, "vllm_local", None, "t") is None
    assert calls == [] and not hasattr(ex["agentic"], "pre_attempt_hook") and not hasattr(ex["linear"], "pre_attempt_hook")


def test_prepare_sets_hook_on_agentic_only_without_injection(monkeypatch):
    calls = []
    _fake_sr(monkeypatch, calls)
    ex = {"linear": FakeEx(), "agentic": FakeEx()}
    name = SP.attach_prepare(ex, {"base_url": "http://x/v1", "temperature": 0.0}, "vllm_local",
                             {"plugin": "back_to_back", "prepare": "bfcl"}, "bfcl_multi_turn_base_27")
    assert name == "bfcl" and calls == [("load", "alems.harness.prepare", "bfcl")]
    hook = ex["agentic"].pre_attempt_hook
    assert hook[0] == "hook" and hook[1] == "http://x/v1" and hook[2] == "B0"
    assert ex["agentic"]._raf_plan == {"task": "bfcl_multi_turn_base_27", "policy": "B0"}
    assert not hasattr(ex["linear"], "pre_attempt_hook")
