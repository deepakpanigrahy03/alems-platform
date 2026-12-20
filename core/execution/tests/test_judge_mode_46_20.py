"""46.20: judge mode option in judgment_engine."""
import sqlite3
from types import SimpleNamespace

import core.execution.judgment_engine as je


class _Boom:
    def score(self, **kw):
        raise AssertionError("adapter must not be called in offline mode")


class _Fixed:
    def score(self, **kw):
        return SimpleNamespace(score=1.0, confidence=1.0, reasoning="ok", expected_value="x")


def _conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE task_quality_config (task_category TEXT, judge_method TEXT, "
              "n_judges INTEGER, threshold REAL, judge_model_set TEXT)")
    return c


def test_offline_skips_llm_judge(monkeypatch):
    monkeypatch.setattr(je, "_judge_mode", lambda: ("offline", ("llm_judge",)))
    monkeypatch.setattr(je, "_adapter", _Boom())
    out = je.judge(conn=None, task_category="reasoning",
                   expectation=SimpleNamespace(scorer_type="llm_judge"), model_output="ans")
    assert out.result.pass_fail is None
    assert out.result.normalized_score is None
    assert out.result.score_method == "judge_offline"
    assert out.per_judge == []
    assert out.actual_output == "ans"


def test_offline_keeps_exact_match(monkeypatch):
    monkeypatch.setattr(je, "_judge_mode", lambda: ("offline", ("llm_judge",)))
    monkeypatch.setattr(je, "_adapter", _Fixed())
    out = je.judge(conn=_conn(), task_category="qa",
                   expectation=SimpleNamespace(scorer_type="exact_match"), model_output="x")
    assert out.result.pass_fail == 1
    assert out.result.score_method != "judge_offline"


def test_online_calls_llm_judge(monkeypatch):
    monkeypatch.setattr(je, "_judge_mode", lambda: ("online", ("llm_judge",)))
    monkeypatch.setattr(je, "_adapter", _Fixed())
    out = je.judge(conn=_conn(), task_category="reasoning",
                   expectation=SimpleNamespace(scorer_type="llm_judge"), model_output="x")
    assert out.result.score_method != "judge_offline"


def test_default_mode_is_offline():
    mode, skip = je._judge_mode()
    assert mode == "offline"
    assert "llm_judge" in skip
