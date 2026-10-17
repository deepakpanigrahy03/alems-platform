"""
Tests for round 3 (laya_export_r3.py, laya_cv_r3.py). No GPU, no network.
Run: pytest scripts/raf/tests/test_laya_r3.py -q
"""

import json
import random
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import laya_cv_r3 as r3  # noqa: E402
import laya_export_r3 as ex  # noqa: E402


def make_store(path: Path) -> None:
    c = sqlite3.connect(str(path))
    c.executescript("""
    CREATE TABLE goal_attempt (attempt_id INTEGER, goal_id INTEGER, attempt_number INTEGER, run_id INTEGER);
    CREATE TABLE llm_interactions (interaction_id INTEGER PRIMARY KEY, run_id INTEGER, step_index INTEGER,
        prompt TEXT, prompt_tokens INTEGER, error_message TEXT, request_start_ns INTEGER);
    """)
    c.execute("INSERT INTO goal_attempt VALUES (1, 7, 1, 100)")
    c.execute("INSERT INTO goal_attempt VALUES (2, 7, 2, 200)")
    early = [{"role": "user", "content": "first"}]
    late = [{"role": "system", "content": "s"}, {"role": "user", "content": "old"},
            {"role": "tool", "content": "t1"}, {"role": "user", "content": "do the thing"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"function": {"name": "old_fn", "arguments": "{}"}},
                {"function": {"name": "set_door", "arguments": "{\"locked\": true}"}}]},
            {"role": "tool", "content": "t2"},
            {"role": "tool", "content": "t3"}, {"role": "tool", "content": [{"type": "text", "text": "t4"}]}]
    c.execute("INSERT INTO llm_interactions VALUES (1, 100, 0, ?, 50, NULL, 1)", (json.dumps(early),))
    c.execute("INSERT INTO llm_interactions VALUES (2, 100, 1, ?, 900, 'HTTP 429', 2)", (json.dumps(late),))
    c.execute("INSERT INTO llm_interactions VALUES (3, 200, 0, ?, 10, 'AFTER', 3)", (json.dumps(early),))
    c.commit()
    c.close()


def r2_record(**kw):
    rec = {"example_id": "e1", "decision": "ear_recovery_success", "task": "bfcl_multi_turn_base_1",
           "goal_id": 7, "attempt": 2, "cls": "rate_limit", "cls_plan": "persistent_rate_limit",
           "depth": "SR", "cache": "warm", "label": 1, "text": "old", "ctx_json": "{}",
           "template_version": "v3", "export_version": "1.2.0"}
    rec.update(kw)
    return rec


def test_export_reads_failed_attempt_only(tmp_path):
    store = tmp_path / "s.db"
    make_store(store)
    stats = {k: 0 for k in ("no_failed_run", "no_calls", "bad_prompt", "no_prompt_tokens", "no_error", "no_tool_reply")}
    out = ex.enrich(ex.open_ro(str(store)), r2_record(), stats)
    assert out["user_turn"] == "do the thing"
    assert out["tool_replies"] == ["t2", "t3", "t4"]
    assert out["calls_done"] == 2 and out["context_tokens"] == 900
    assert out["error"] == "HTTP 429"  # attempt 2 ("AFTER") never read
    assert out["last_call"] == 'set_door({"locked": true})'
    assert out["tokens_estimated"] is False
    assert "text" not in out and "ctx_json" not in out
    assert (out["template_version"], out["export_version"]) == ("r3", "r3.2.0")


def test_export_error_falls_back_to_ctx(tmp_path):
    store = tmp_path / "s.db"
    make_store(store)
    c = sqlite3.connect(str(store))
    c.execute("UPDATE llm_interactions SET error_message = NULL, prompt_tokens = NULL")
    c.commit()
    c.close()
    stats = {k: 0 for k in ("no_failed_run", "no_calls", "bad_prompt", "no_prompt_tokens", "no_error", "no_tool_reply")}
    out = ex.enrich(ex.open_ro(str(store)), r2_record(ctx_json='{"error": "tool said boom"}'), stats)
    assert out["error"] == "tool said boom" and stats["error_from_ctx"] == 1
    assert out["tokens_estimated"] is True and out["context_tokens"] > 0


def test_export_store_is_read_only(tmp_path):
    store = tmp_path / "s.db"
    make_store(store)
    with pytest.raises(sqlite3.OperationalError):
        ex.open_ro(str(store)).execute("DELETE FROM goal_attempt")


def test_export_counts_missing_run(tmp_path):
    store = tmp_path / "s.db"
    make_store(store)
    stats = {k: 0 for k in ("no_failed_run", "no_calls", "bad_prompt", "no_prompt_tokens", "no_error", "no_tool_reply")}
    assert ex.enrich(ex.open_ro(str(store)), r2_record(goal_id=99), stats) is None
    assert stats["no_failed_run"] == 1


def r3_rec(i, task, cls="rate_limit", label=1):
    return {"example_id": "x%d" % i, "task": task, "cls": cls, "cls_plan": cls, "depth": "SR",
            "cache": "warm", "attempt": 2, "label": label, "user_turn": "u%d" % i,
            "tool_replies": ["a", "b", "c%d" % i], "error": "err", "calls_done": i, "context_tokens": 10 * i,
            "last_call": "fn%d()" % i}


def test_render_has_no_forbidden_content():
    r = r3_rec(1, "bfcl_multi_turn_base_1")
    r["cls_plan"] = "persistent_rate_limit"
    text = r3.render(r, 0.83)
    assert "prior: 0.83" in text and "tool[-1]: c1" in text and "call: fn1()" in text
    assert "call:" not in r3.render(r, 0.83, with_call=False)
    assert r3.forbidden(r, text) == []
    r["user_turn"] = "see multi_turn_base_1"
    assert "task id" in r3.forbidden(r, r3.render(r, 0.5))


def test_inner_beta_never_sees_own_task():
    rows = [r3_rec(i, "t%d" % (i % 10), label=i % 2) for i in range(60)]
    ib = r3.inner_beta(rows)
    assert set(ib) == {r["example_id"] for r in rows}
    # Flip all labels of task t0; its rows' inner prior must not move.
    flipped = [dict(r, label=1 - r["label"]) if r["task"] == "t0" else r for r in rows]
    ib2 = r3.inner_beta(flipped)
    for r in rows:
        if r["task"] == "t0":
            assert ib[r["example_id"]] == ib2[r["example_id"]]


def test_shuffle_keeps_class_option_label():
    rows = [r3_rec(i, "t%d" % i, cls="c%d" % (i % 3), label=i % 2) for i in range(20)]
    sh = r3.shuffle_traj(rows, 5)
    for a, b in zip(rows, sh):
        for k in ("example_id", "task", "cls", "depth", "cache", "label", "attempt"):
            assert a[k] == b[k]
    assert sorted(r["user_turn"] for r in sh) == sorted(r["user_turn"] for r in rows)
    assert [r["user_turn"] for r in sh] != [r["user_turn"] for r in rows]
    assert all(r["calls_done"] * 10 == r["context_tokens"] for r in sh)  # bundles move whole


def test_stack_ignores_noise_and_uses_signal():
    rng = random.Random(0)
    beta, noise, signal, y = [], [], [], []
    for _ in range(2000):
        b = rng.uniform(0.2, 0.9)
        yi = int(rng.random() < b)
        beta.append(b)
        y.append(yi)
        noise.append(rng.uniform(0.05, 0.95))
        signal.append(0.9 if yi else 0.1)
    w = r3.fit_stack([(r3.logit(b), r3.logit(n)) for b, n in zip(beta, noise)], y)
    assert abs(w[1]) < 0.15 and 0.7 < w[0] < 1.3
    w2 = r3.fit_stack([(r3.logit(b), r3.logit(s)) for b, s in zip(beta, signal)], y)
    assert w2[1] > 1.0


def test_verdict_rule():
    def blk(lo, hi):
        return {"laya_cal_minus_beta_brier": {"ci95": [lo, hi]}}
    assert r3.verdict({"subsets": {"all": blk(-0.02, -0.01), "x": blk(-0.05, 0.02)}})["win"]
    assert not r3.verdict({"subsets": {"all": blk(-0.02, -0.01), "x": blk(0.01, 0.05)}})["win"]
    assert not r3.verdict({"subsets": {"all": blk(-0.02, 0.001)}})["win"]
