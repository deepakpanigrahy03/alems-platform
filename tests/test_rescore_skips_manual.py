"""46.29: rescore skips manual verdicts. Author: Deepak Panigrahy. Run: python3 tests/test_rescore_skips_manual.py"""
import os, sqlite3, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.cli import cmd_rescore as cr  # noqa: E402


def main():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    CREATE TABLE runs (run_id INTEGER PRIMARY KEY);
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, task_id TEXT, workflow_type TEXT,
      winning_run_id INTEGER, success_assessed INTEGER, success_criterion TEXT, success_assessed_by TEXT);
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, run_id INTEGER);
    CREATE VIEW v_goal_attempt AS SELECT goal_id, attempt_id, run_id, NULL AS pass_fail, 1 AS is_winning FROM goal_attempt;
    CREATE TABLE llm_interactions (run_id INTEGER, prompt TEXT);
    """)
    for g, by in ((1, "rescore:v1:x"), (2, "manual:verdict_corrections_for_store.csv"), (3, None)):
        con.execute("INSERT INTO runs VALUES (?)", (100 + g,))
        con.execute("INSERT INTO goal_execution VALUES (?, 't', 'linear', ?, 1, 'pass_fail', ?)", (g, 100 + g, by))
        con.execute("INSERT INTO goal_attempt VALUES (?, ?, ?)", (200 + g, g, 100 + g))
    cr._score_goal = lambda con, g, rules, ax, bench: (1, "stub", None)
    assert [r["goal_id"] for r in cr._plan(con, {}, None, None, "pass_fail", True)] == [1, 3]   # also with reassess
    print("test_rescore_skips_manual: ok")


if __name__ == "__main__":
    main()
