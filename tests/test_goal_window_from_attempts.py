"""Older-path goal rows get start/finish/wall time from their attempts; normal rows are left alone."""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.execution.goal_tracker import sync_goal_window_from_attempts  # noqa: E402

ER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core", "execution",
                  "experiment_runner.py")


def _db():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    CREATE TABLE goal_execution (goal_id INTEGER, started_at TEXT, finished_at TEXT, wall_time_ms REAL);
    CREATE TABLE goal_attempt (attempt_id INTEGER, goal_id INTEGER, started_at_ns INTEGER, finished_at_ns INTEGER);
    INSERT INTO goal_execution VALUES (1, '2026-12-05 21:56:48+00:00', '2026-12-05 21:56:48+00:00', NULL);
    INSERT INTO goal_execution VALUES (2, '2026-12-09 10:16:20+00:00', '2026-12-09 10:17:57+00:00', 97000);
    INSERT INTO goal_attempt VALUES (11, 1, 1796507753630355791, 1796507807329866559);
    INSERT INTO goal_attempt VALUES (21, 2, 1796507753630355791, 1796507807329866559);
    """)
    return con


def test_equal_times_are_replaced_from_attempts():
    con = _db()
    sync_goal_window_from_attempts(con, 11)
    s, f, w = con.execute("SELECT started_at, finished_at, wall_time_ms FROM goal_execution WHERE goal_id=1").fetchone()
    assert s == "2026-12-05 21:55:53+00:00" and f == "2026-12-05 21:56:47+00:00"
    assert w == 53700.0


def test_normal_rows_are_left_alone():
    con = _db()
    sync_goal_window_from_attempts(con, 21)
    assert con.execute("SELECT started_at, finished_at, wall_time_ms FROM goal_execution WHERE goal_id=2"
                       ).fetchone() == ("2026-12-09 10:16:20+00:00", "2026-12-09 10:17:57+00:00", 97000)


def test_called_after_every_attempt_backfill():
    src = open(ER, encoding="utf-8").read()
    assert src.count("UPDATE goal_attempt SET started_at_ns = ?, finished_at_ns = ? WHERE attempt_id = ?") == \
        src.count("sync_goal_window_from_attempts(")
