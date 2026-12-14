"""
Tests for spec 46.15: the heat step (SDK and session runner) and the warm_start_pairs plan.

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0
"""
import pytest

from alems_sdk.session_plan import Outcome, heat, goal
from core.execution.session_plan import SessionPlanError, _run_heat, check_step
from extensions.thermal_exposure.pacing import WarmStartPairs

PARAMS = {"goals": ["t1", "t2", "t3"], "workflows": ["linear", "agentic"], "repeats": 1, "seed": 1214,
          "target_c": 65.0, "max_s": 600, "chunk_tokens": 65, "heat_prompt": "write"}


class _Clock(object):
    def __init__(self):
        self.t = 0.0

    def mono(self):
        return self.t

    def utc(self):
        return int(self.t * 1e9)


def _deps(temps, clock, chunk_s=5.0, fail=False):
    seq = iter(temps)
    calls = []

    def chunk(provider, tokens, prompt):
        calls.append((provider, tokens, prompt))
        clock.t += chunk_s
        if fail:
            raise RuntimeError("server down")
    return {"hottest_c": lambda: next(seq), "heat_chunk": chunk, "mono": clock.mono, "utc_ns": clock.utc,
            "refusal": type("Refused", (Exception,), {})}, calls


def test_order_has_both_arms_per_pair_and_is_reproducible():
    o1, o2 = WarmStartPairs.order(PARAMS), WarmStartPairs.order(PARAMS)
    assert o1 == o2 and len(o1) == 12
    for task in PARAMS["goals"]:
        for wf in PARAMS["workflows"]:
            assert sorted(a for t, w, a, _ in o1 if (t, w) == (task, wf)) == ["cool", "warm"]


def test_order_interleaves_arms():
    arms = [a for _, _, a, _ in WarmStartPairs.order(PARAMS)]
    assert arms[:6].count("warm") not in (0, 6)   # never all warm (or all cool) first


def _plan():
    p = WarmStartPairs()
    p.start(PARAMS, {"tasks": PARAMS["goals"], "providers": ["vllm_local"]})
    return p


def test_warm_goal_gets_a_heat_step_first_cool_does_not():
    p = _plan()
    hist = []
    for task, wf, arm, slot in p.seq[:4]:
        step = p.next_step(hist)
        if arm == "warm":
            assert step.kind == "heat" and step.target_c == 65.0 and step.tokens == 65
            hist.append(Outcome(step=step, status="completed"))
            step = p.next_step(hist)
        assert step.kind == "goal" and step.task_id == task and step.meta["arm"] == arm
        hist.append(Outcome(step=step, status="completed"))


def test_heat_stops_at_target_and_records_temperatures():
    clock = _Clock()
    deps, calls = _deps([55.0, 60.0, 64.0, 66.5], clock)
    out = _run_heat(heat(65, 600, 65, "write"), "vllm_local", deps)
    assert out.hold_achieved and out.success and len(calls) == 3
    assert (out.start_c, out.end_c, out.actual_s) == (55.0, 66.5, 15.0)


def test_heat_already_warm_sends_nothing():
    clock = _Clock()
    deps, calls = _deps([70.0], clock)
    out = _run_heat(heat(65, 600, 65, "write"), "vllm_local", deps)
    assert out.hold_achieved and calls == []


def test_heat_stops_at_max_s_as_failed():
    clock = _Clock()
    deps, calls = _deps([50.0] * 10, clock)
    out = _run_heat(heat(65, 12, 65, "write"), "vllm_local", deps)
    assert out.status == "failed" and not out.hold_achieved and "not reached" in out.failure_reason
    assert len(calls) == 3


def test_blind_guard_ends_heat_as_failed():
    clock = _Clock()
    deps, _ = _deps([None], clock)
    out = _run_heat(heat(65, 600, 65, "write"), "vllm_local", deps)
    assert out.status == "failed" and out.failure_reason.startswith("blind")


def test_chunk_error_ends_heat_as_error():
    clock = _Clock()
    deps, _ = _deps([50.0, 50.0], clock, fail=True)
    out = _run_heat(heat(65, 600, 65, "write"), "vllm_local", deps)
    assert out.status == "error" and "server down" in out.failure_reason


def test_check_step_accepts_heat_and_refuses_a_bad_one():
    check_step(heat(65, 600, 65, "write"), ["t1"], ["vllm_local"])
    with pytest.raises(SessionPlanError):
        check_step(heat(65, 600, 65, ""), ["t1"], ["vllm_local"])


def test_old_plans_steps_unchanged():
    check_step(goal("t1", "linear"), ["t1"], ["vllm_local"])


def test_warm_only_arm_heats_before_every_goal():
    params = dict(PARAMS, arms=["warm"])
    assert [a for _, _, a, _ in WarmStartPairs.order(params)] == ["warm"] * 6
    p = WarmStartPairs()
    p.start(params, {"tasks": PARAMS["goals"], "providers": ["vllm_local"]})
    hist = []
    for _ in range(3):
        step = p.next_step(hist)
        assert step.kind == "heat"
        hist.append(Outcome(step=step, status="completed"))
        step = p.next_step(hist)
        assert step.kind == "goal" and step.meta["arm"] == "warm"
        hist.append(Outcome(step=step, status="completed"))


def test_default_arms_unchanged_for_existing_profiles():
    assert WarmStartPairs.order(PARAMS) == WarmStartPairs.order(dict(PARAMS, arms=["cool", "warm"]))


def test_bad_arms_are_refused():
    assert any("arms" in e for e in WarmStartPairs.validate(dict(PARAMS, arms=["hot"])))
    assert any("arms" in e for e in WarmStartPairs.validate(dict(PARAMS, arms=["warm", "warm"])))
