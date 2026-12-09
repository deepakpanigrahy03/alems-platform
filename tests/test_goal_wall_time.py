"""goal_execution.wall_time_ms is written by finish_goal() from the same timestamps as finished_at."""
import os
import sqlite3

GT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core", "execution", "goal_tracker.py")


def test_finish_goal_writes_wall_time_with_finished_at():
    src = open(GT, encoding="utf-8").read()
    i = src.index("UPDATE goal_execution SET")
    block = src[i:i + 900]
    assert "wall_time_ms" in block and "finished_at" in block


def test_wall_time_arithmetic_is_exact_to_the_millisecond():
    con = sqlite3.connect(":memory:")
    q = "SELECT ROUND((julianday(?) - julianday(?)) * 86400000)"
    assert con.execute(q, ("2026-12-09 10:17:57+00:00", "2026-12-09 10:16:20+00:00")).fetchone()[0] == 97000
    # multi-attempt goal: the span runs from the goal's start to its final finish, retries and waits included
    assert con.execute(q, ("2026-12-09 10:20:00.250+00:00", "2026-12-09 10:16:20+00:00")).fetchone()[0] == 220250
