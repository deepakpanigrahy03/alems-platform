"""45.8 bugs 1 and 4."""
import sqlite3
import subprocess

import core.serving.server_age as sa


def test_boot_time_falls_back_to_sysctl(monkeypatch):
    real_open = open

    def no_proc(path, *a, **k):
        if path == "/proc/stat":
            raise OSError("no /proc")
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", no_proc)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: type("R", (), {
        "stdout": "{ sec = 1733700000, usec = 5 } Mon Dec  9"})())
    assert sa.boot_time_s() == 1733700000.0


def test_wall_time_sql_from_iso_start():
    # The same expression finish_goal now uses, on the ISO format _now_utc writes.
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE g (started_at TEXT, wall_time_ms REAL)")
    c.execute("INSERT INTO g VALUES ('2026-12-09T10:00:00.000Z', NULL)")
    c.execute("UPDATE g SET wall_time_ms = (julianday(?) - julianday(started_at)) * 86400000.0",
              ("2026-12-09T10:00:01.500Z",))
    assert abs(c.execute("SELECT wall_time_ms FROM g").fetchone()[0] - 1500.0) < 1.0
    c.execute("UPDATE g SET started_at = NULL")
    c.execute("UPDATE g SET wall_time_ms = "
              "(julianday('2026-12-09T10:00:01Z') - julianday(started_at)) * 86400000.0")
    assert c.execute("SELECT wall_time_ms FROM g").fetchone()[0] is None  # NULL, not 0.0


def test_finish_goal_sets_wall_time():
    src = open("core/execution/goal_tracker.py").read()
    assert "wall_time_ms   = ROUND((julianday(?) - julianday(started_at))" in src
