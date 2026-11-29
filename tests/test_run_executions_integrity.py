"""
Integrity check for run loop records (scripts/test_exp_integrity.check_run_executions).
"""
import importlib.util
import sqlite3
from pathlib import Path

import pytest

from core.database.schema import CREATE_RUN_EXECUTIONS

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("exp_integrity", str(ROOT / "scripts" / "test_exp_integrity.py"))
integ = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(integ)


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE experiments (exp_id INTEGER PRIMARY KEY, group_id TEXT)")
    c.execute("CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, exp_id INTEGER)")
    c.executescript(CREATE_RUN_EXECUTIONS)
    c.execute("INSERT INTO experiments VALUES (1, 'c1'), (2, 'session_x')")
    c.executemany("INSERT INTO goal_execution VALUES (?, 1)", [(10,), (11,)])
    return c


def _row(c, key, lid, state, goal_id=None, decision=None, rtype="goal", attempt=None):
    c.execute("INSERT INTO run_executions (execution_key, row_type, campaign_id, session_attempt_id, logical_goal_id, "
              "rerun_index, state, goal_id, decision, file_sha256, settings_json, claimed_utc_ns) "
              "VALUES (?, ?, 'c1', ?, ?, 0, ?, ?, ?, 'sha', '{}', 1)", (key, rtype, attempt, lid, state, goal_id, decision))


def test_not_a_campaign_is_skipped(conn):
    assert integ.check_run_executions(conn, 2, [10]) == []


def test_clean_campaign_passes(conn):
    _row(conn, "k1", "b#0", "decided", 10, "accept")
    _row(conn, "k2", "b#1", "decided", 11, "accept")
    assert integ.check_run_executions(conn, 1, [10, 11]) == []


def test_problems_reported(conn):
    _row(conn, "k1", "b#0", "decided", 10, "accept")
    _row(conn, "k2", "b#0", "decided", 10, "accept")        # accepted twice
    _row(conn, "k3", "b#1", "claimed")                       # crash or running
    _row(conn, "k4", "b#2", "interrupted_unknown")
    _row(conn, "s1", "session", "open", rtype="session", attempt="s1")
    text = " ".join(str(r) for r in integ.check_run_executions(conn, 1, [10, 11]))
    for needle in ("without an execution row", "accepted more than once", "claimed", "interrupted", "never closed"):
        assert needle in text
