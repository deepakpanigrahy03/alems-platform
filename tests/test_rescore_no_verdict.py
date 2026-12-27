"""46.27: no verdict for goals that cannot be judged. Author: Deepak Panigrahy.
Run: python3 tests/test_rescore_no_verdict.py"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.cli import cmd_rescore as cr  # noqa: E402


def _store():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    CREATE TABLE runs (run_id INTEGER PRIMARY KEY);
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, task_id TEXT, workflow_type TEXT,
      winning_run_id INTEGER, success_assessed INTEGER, success_criterion TEXT);
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, run_id INTEGER);
    CREATE VIEW v_goal_attempt AS SELECT goal_id, attempt_id, run_id, NULL AS pass_fail, 1 AS is_winning FROM goal_attempt;
    CREATE TABLE llm_interactions (run_id INTEGER, prompt TEXT);
    INSERT INTO runs VALUES (11), (12), (13);
    INSERT INTO goal_execution VALUES (1, 'gsm8k_t1_001', 'agentic', 11, NULL, NULL);
    INSERT INTO goal_attempt VALUES (101, 1, 11);
    INSERT INTO llm_interactions VALUES (11, 'Plan the steps. Task: None');
    INSERT INTO goal_execution VALUES (2, 'gsm8k_t1_001', 'linear', NULL, NULL, NULL);
    INSERT INTO goal_attempt VALUES (102, 2, -1);
    INSERT INTO goal_execution VALUES (3, 'gsm8k_multi_step', 'linear', 13, NULL, NULL);
    INSERT INTO goal_attempt VALUES (103, 3, 13);
    INSERT INTO llm_interactions VALUES (13, 'Task: what is 2+2');
    INSERT INTO goal_execution VALUES (4, 'gsm8k_multi_step', 'linear', NULL, NULL, NULL);
    INSERT INTO goal_attempt VALUES (104, 4, 12);
    INSERT INTO llm_interactions VALUES (12, 'Task: what is 3+3');
    """)
    return con


def main():
    con = _store()
    goals = {r["goal_id"]: r for r in (dict(zip([d[0] for d in c.description], row))
                                       for c in [con.execute(cr.SQL_GOALS)] for row in c)}
    assert goals[2]["n_runs"] == 0 and goals[1]["n_runs"] == 1
    assert cr._score_goal(con, goals[1], {}, None, None)[1] == "no_question"
    assert cr._score_goal(con, goals[2], {}, None, None)[1] == "no_run"

    real = cr._score_goal
    def stub(con, g, rules, ax, bench):
        if g["goal_id"] in (1, 2):
            return real(con, g, rules, ax, bench)
        if g["goal_id"] == 3:
            return 0, "candidate_crash", None
        return None, "not_completed", None           # goal 4: a run, but the attempt failed
    cr._score_goal = stub
    rows = {r["goal_id"]: r for r in cr._plan(con, {}, None, None, "pass_fail", False)}
    for g in (1, 2, 3):
        assert rows[g]["after"] is None and rows[g].get("no_verdict") and not rows[g]["write_pass"], rows[g]
    assert rows[4]["after"] == 0 and not rows[4].get("no_verdict")   # failed with a run stays 0

    from core.attribution import rescore as rs, success_assessment as sa
    seen = []
    sa.assess_success = lambda con, gid, *a, **k: seen.append(gid)
    rs.apply_rows(con, list(rows.values()), "pass_fail", "test", False)
    assert seen == [4], seen                          # nothing written for the no verdict goals
    print("test_rescore_no_verdict: ok")


if __name__ == "__main__":
    main()
