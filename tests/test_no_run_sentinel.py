"""Attempts without a run (run_id -1) always carry a failure_type."""
import sqlite3

from core.execution.goal_execution_manager import _mark_no_run_attempts


def _db():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, "
              "run_id INTEGER, failure_type TEXT)")
    c.executemany("INSERT INTO goal_attempt VALUES (?,?,?,?)", [
        (1, 7, -1, None),          # run could not be saved
        (2, 7, -1, "abandoned"),   # existing type kept
        (3, 7, 55, None),          # has a run: untouched
        (4, 7, -1, None),          # no run, no type, not in the failed list
        (5, 8, -1, None),          # other goal: untouched
    ])
    return c


def test_types_filled_and_kept():
    c = _db()
    n = _mark_no_run_attempts(c, 7, [1])
    got = dict(c.execute("SELECT attempt_id, failure_type FROM goal_attempt").fetchall())
    assert got[1] == "incomplete_persistence" and got[2] == "abandoned"
    assert got[3] is None and got[4] == "no_run_unclassified" and got[5] is None
    assert n == 1
    assert c.execute("SELECT COUNT(*) FROM goal_attempt WHERE goal_id=7 AND run_id=-1 "
                     "AND failure_type IS NULL").fetchone()[0] == 0
