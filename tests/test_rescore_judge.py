"""
Test: rescore judge (family rule, verdict parsing, retry with backoff, invalid output, kappa, sampling).

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

import pytest

from core.attribution import rescore_judge as rj

CFG = rj.load_config()


def test_config_families_and_second_judges_never_grade_own_family():
    for fam in ("qwen", "mistral", "granite", "gpt-oss"):
        j = rj.pick_judge(CFG, "second", fam)
        assert j["family"] != fam
        assert rj.pick_judge(CFG, "primary", fam)["family"] == "nemotron"


def test_family_rule_refuses_own_family_and_unknown():
    with pytest.raises(ValueError):
        rj.pick_judge(CFG, "primary", "nemotron")
    with pytest.raises(ValueError):
        rj.pick_judge(CFG, "second", None)
    assert rj.family_of("Qwen3 30B A3B Instruct 2507 FP8 (vLLM GPU)", CFG["families"]) == "qwen"
    assert rj.family_of("Mistral Small 3.2 24B Instruct 2506 (vLLM GPU)", CFG["families"]) == "mistral"
    assert rj.family_of("unknown", CFG["families"]) is None


def test_parse_verdict():
    assert rj.parse_verdict('ok {"pass": 1, "score": 0.9, "reason": "meets all"}')["pass"] == 1
    assert rj.parse_verdict('{"pass": "yes", "reason": "x"}') is None
    assert rj.parse_verdict("no json here") is None


def test_retry_backoff_on_429_then_success():
    replies = [(429, {"Retry-After": "1"}, ""), (503, {}, ""), (200, {}, '{"pass": 0, "reason": "wrong"}')]
    slept = []
    out, why = rj.call_with_retry(CFG["judges"]["primary"], [], CFG["pace"],
                                  call=lambda j, m, t: replies.pop(0), sleep=slept.append)
    assert why == "ok" and '"pass": 0' in out and slept[:2] == [1, 2]


def test_client_error_is_not_retried():
    calls = []
    out, why = rj.call_with_retry(CFG["judges"]["primary"], [], CFG["pace"],
                                  call=lambda j, m, t: calls.append(1) or (404, {}, "gone"), sleep=lambda s: None)
    assert out is None and why == "http_404" and len(calls) == 1


def test_invalid_output_asked_twice_then_null():
    calls = []
    v, why, raw = rj.judge_once(CFG["judges"]["primary"], CFG, "general", "task", "answer",
                                call=lambda j, m, t: calls.append(1) or (200, {}, "not json"), sleep=lambda s: None)
    assert v is None and why == "judge_invalid_output" and len(calls) == 2


def test_judge_never_sees_model_name():
    msgs = rj.build_messages(CFG, "coding", "write a sort", "def f(): pass")
    assert "Mistral" not in msgs[0]["content"] and "Qwen" not in msgs[0]["content"]


def test_kappa_known_value():
    k, hw, n = rj.cohen_kappa([(1, 1), (1, 1), (0, 0), (1, 0)])
    assert n == 4 and abs(k - 0.5) < 1e-9
    assert rj.cohen_kappa([(1, 1), (1, 1)])[0] is None   # one class only: undefined


def test_stratified_sample_seeded_and_per_category():
    goals = [{"goal_id": i, "category": "a" if i < 20 else "b"} for i in range(30)]
    s1 = rj.stratified_sample(goals, 0.1, 1212)
    assert s1 == rj.stratified_sample(goals, 0.1, 1212)
    assert {g["category"] for g in s1} == {"a", "b"} and len(s1) == 3


def _store(path):
    import sqlite3
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE experiments(exp_id INTEGER PRIMARY KEY, model_name);"
        "CREATE TABLE goal_execution(goal_id INTEGER PRIMARY KEY, exp_id, task_id, winning_run_id, workflow_type, success_assessed,"
        " success_criterion, success_assessed_by);"
        "CREATE TABLE goal_attempt(attempt_id INTEGER PRIMARY KEY, goal_id, run_id);"
        "CREATE TABLE llm_interactions(interaction_id INTEGER PRIMARY KEY, run_id, prompt, response);"
        "CREATE TABLE orchestration_events(run_id, event_type, tool_name, tool_success, tool_result_rows, start_time_ns);"
        "CREATE TABLE rescore_judgments(judgment_id INTEGER PRIMARY KEY, goal_id, judge_role, judge_model, judge_rev,"
        " judge_family, answer_family, rubric_version, prompt_sha256, pass, score, reason, raw_json, assessed_at_utc,"
        " assessed_by, null_reason);"
        "INSERT INTO experiments VALUES (1, 'Mistral 7B Instruct (vLLM GPU)'), (2, 'Qwen3 4B Instruct 2507 (vLLM GPU)');"
        "INSERT INTO goal_execution VALUES (1, 1, 'experiment_planning', 10, 'agentic', 1, 'completed', 'runtime'),"
        " (2, 2, 'bug_fixing', 20, 'agentic', 1, 'completed', 'runtime'), (3, 1, 'gsm8k_t1_001', 30, 'linear', 1, 'pass_fail', 'rescore:v1:x'),"
        " (4, 1, 'orchestration_overhead_measure', 40, 'agentic', 1, 'completed', 'runtime'),"
        " (5, 1, 'db_query_analysis', 50, 'linear', 1, 'completed', 'runtime'),"
        " (6, 2, 'db_query_analysis', 60, 'agentic', 1, 'completed', 'runtime');"
        "INSERT INTO goal_attempt VALUES (1,1,10),(2,2,20),(3,3,30),(4,4,40),(5,5,50),(6,6,60);"
        "INSERT INTO llm_interactions VALUES (1,10,'plan a study','step 1...'),(2,20,'fix the bug','the cause is x'),"
        " (3,30,'q','3'),(4,40,'q','a'),(5,50,'use the db','x'),(6,60,'use the db','y');")
    c.commit()
    c.close()


def test_primary_end_to_end_dry_run_and_apply(tmp_path, monkeypatch):
    import argparse
    import json
    import sqlite3
    db, rules = tmp_path / "s.db", tmp_path / "r.json"
    _store(db)
    rules.write_text(json.dumps({"gsm8k_t1_001": {"type": "numeric", "expected": "3"}}))
    monkeypatch.setattr(rj, "task_categories", lambda: {"experiment_planning": "planning", "bug_fixing": "coding",
                                                        "orchestration_overhead_measure": "orchestration",
                                                        "db_query_analysis": "multi_tool"})
    monkeypatch.setattr(rj, "tool_task_ids", lambda: {"db_query_analysis"})
    monkeypatch.setattr(rj, "task_prompts", lambda: {"experiment_planning": "Plan an energy study."})
    seen = []
    real_build = rj.build_messages
    monkeypatch.setattr(rj, "build_messages", lambda c, k, tp, a, tr="": seen.append(tp) or real_build(c, k, tp, a, tr))
    monkeypatch.setattr(rj, "http_call", lambda j, m, t: (200, {}, '{"pass": 1, "score": 1, "reason": "ok"}'))
    monkeypatch.setattr(rj.time, "sleep", lambda s: None)
    a = argparse.Namespace(judge="primary", judge_config=None, kappa=False, rules=str(rules), sample=0.1,
                           seed=1212, limit=None, audit=None, apply=False, handcheck=None, handcheck_out=None)
    assert rj.handle(a, str(db)) == 0
    c = sqlite3.connect(str(db))
    assert c.execute("SELECT COUNT(*) FROM rescore_judgments").fetchone()[0] == 0      # dry run
    assert "Plan an energy study." in seen and "plan a study" not in seen      # the task's prompt, not the planner's
    a.apply = True
    assert rj.handle(a, str(db)) == 0
    got = dict(c.execute("SELECT goal_id, success_criterion FROM goal_execution").fetchall())
    assert got == {1: "judge", 2: "judge", 3: "pass_fail", 4: "completed", 5: "judge", 6: "judge"}
    nulls = dict(c.execute("SELECT goal_id, null_reason FROM rescore_judgments WHERE pass IS NULL").fetchall())
    assert nulls == {5: "no_tools_in_workflow", 6: "tools_not_executed"}       # option B, no judge call
    assert c.execute("SELECT COUNT(*) FROM rescore_judgments").fetchone()[0] == 4
    assert rj.handle(a, str(db)) == 0                                           # resume: judged goals skipped
    assert c.execute("SELECT COUNT(*) FROM rescore_judgments").fetchone()[0] == 4
