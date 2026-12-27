"""46.26: rescore goal range. Author: Deepak Panigrahy. Run: python3 tests/test_rescore_goal_range.py"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.cli import cmd_rescore as cr  # noqa: E402


def main():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, task_id TEXT, workflow_type TEXT,
      winning_run_id INTEGER, success_assessed INTEGER, success_criterion TEXT);
    CREATE TABLE v_goal_attempt (goal_id INTEGER, attempt_id INTEGER, run_id INTEGER,
      pass_fail INTEGER, is_winning INTEGER);
    CREATE TABLE goal_attempt (attempt_id INTEGER, goal_id INTEGER, run_id INTEGER);
    CREATE TABLE runs (run_id INTEGER PRIMARY KEY);
    """)
    for g in range(1, 11):
        con.execute("INSERT INTO goal_execution VALUES (?, 't', 'linear', ?, NULL, NULL)", (g, 100 + g))
        con.execute("INSERT INTO v_goal_attempt VALUES (?, ?, ?, NULL, 1)", (g, 200 + g, 100 + g))
    cr._score_goal = lambda con, g, rules, ax, bench: (1, "stub", None)
    crit = "pass_fail"
    assert [r["goal_id"] for r in cr._plan(con, {}, None, None, crit, False)] == list(range(1, 11))
    assert [r["goal_id"] for r in cr._plan(con, {}, None, None, crit, False, 3, 6)] == [3, 4, 5, 6]
    assert [r["goal_id"] for r in cr._plan(con, {}, None, None, crit, False, 8, None)] == [8, 9, 10]
    assert [r["goal_id"] for r in cr._plan(con, {}, None, None, crit, False, None, 2)] == [1, 2]
    assert cr._args(["--goal-from", "3092", "--goal-to", "3917"]).goal_from == 3092
    print("test_rescore_goal_range: ok")


if __name__ == "__main__":
    main()
