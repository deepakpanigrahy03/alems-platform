"""46.18d: _copy_to_attempts writes goal_attempt from runs (no view inside the UPDATE)."""
import sqlite3

from core.attribution.task_energy import _copy_to_attempts


def _store():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE runs (run_id INTEGER PRIMARY KEY, pkg_energy_uj INTEGER, dynamic_energy_uj INTEGER, "
              "wall_energy_uj INTEGER, wall_dynamic_uj INTEGER)")
    c.execute("CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, run_id INTEGER, "
              "task_energy_uj INTEGER, task_dynamic_uj INTEGER, wall_energy_uj INTEGER, wall_dynamic_uj INTEGER, "
              "abort_reason TEXT)")
    c.execute("CREATE VIEW v_goal_attempt AS SELECT * FROM goal_attempt WHERE abort_reason IS NULL")
    c.executemany("INSERT INTO runs VALUES (?,?,?,?,?)", [(1, 100, 40, 120, 50), (2, 200, 80, 220, 90)])
    c.executemany("INSERT INTO goal_attempt (attempt_id, goal_id, run_id) VALUES (?,?,?)",
                  [(10, 7, 1), (11, 7, 2), (12, 8, 2), (13, 7, 0)])
    return c


def test_copy_fills_attempts_of_the_goal_only():
    c = _store()
    _copy_to_attempts(c, 7)
    rows = c.execute("SELECT attempt_id, task_energy_uj, task_dynamic_uj, wall_energy_uj, wall_dynamic_uj "
                     "FROM goal_attempt ORDER BY attempt_id").fetchall()
    assert rows[0] == (10, 100, 40, 120, 50)
    assert rows[1] == (11, 200, 80, 220, 90)
    assert rows[2] == (12, None, None, None, None)   # other goal untouched
    assert rows[3] == (13, None, None, None, None)   # run_id 0 skipped


def test_attempt_without_stored_run_keeps_values():
    c = _store()
    c.execute("UPDATE goal_attempt SET run_id = 99, task_energy_uj = 5 WHERE attempt_id = 10")
    _copy_to_attempts(c, 7)
    assert c.execute("SELECT task_energy_uj FROM goal_attempt WHERE attempt_id = 10").fetchone()[0] == 5
