"""
Tests for campaigns and durable execution records (core/execution/campaign.py, run_executions):
claims, saves, decisions, sessions, resume rules and ledger repair, including crashes at each step.
"""
import json
import re
import sqlite3
from pathlib import Path

import pytest

from core.database.schema import CREATE_RUN_EXECUTIONS
from core.execution.campaign import (Campaign, CampaignError, CampaignLock, ExecutionStore, cut_sessions,
                                     reconcile, repair_ledger, append_line, COLS)

ROOT = Path(__file__).resolve().parents[1]


class _Writer(object):
    """Stands in for the store writer: one auto-committed statement per call."""

    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=None):
        self.conn.execute(sql, params or ())
        self.conn.commit()
        return []


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY)")
    c.executemany("INSERT INTO goal_execution (goal_id) VALUES (?)", [(i,) for i in range(1, 200)])
    c.executescript(CREATE_RUN_EXECUTIONS)
    return c


def _campaign(conn, settings=None, sha="abc"):
    return Campaign(ExecutionStore(_Writer(conn), conn), "c1", "schedule", sha,
                    settings or {"recording": "off", "gate": "idle", "session_goals": 50})


def _line(r):
    return {"execution_key": r["execution_key"], "goal_id": r["goal_id"], "decision": r["decision"]}


def test_schema_matches_migration(conn):
    """schema.py and the migration create the same columns (SC-2)."""
    mig = (ROOT / "migrations" / "schema" / "v135_run_executions.sql").read_text()
    m = sqlite3.connect(":memory:")
    m.execute("CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY)")
    m.executescript(mig)
    cols = lambda c: [(r[1], r[2], r[3]) for r in c.execute("PRAGMA table_info(run_executions)")]
    assert cols(m) == cols(conn)
    assert [r[1] for r in conn.execute("PRAGMA table_info(run_executions)")] == list(COLS)


def test_normal_flow_accept(conn):
    c = _campaign(conn)
    k = c.claim("b1#0", 0)
    c.saved(k, 7)
    c.decide(k, "accept", [])
    s = reconcile(c)
    assert s["done"] == {"b1#0"} and not s["rerun_next"]


def test_claim_twice_is_one_row(conn):
    c = _campaign(conn)
    c.claim("b1#0", 0)
    c.claim("b1#0", 0)
    assert conn.execute("SELECT COUNT(*) FROM run_executions").fetchone()[0] == 1


def test_crash_after_claim_marks_interrupted(conn):
    c = _campaign(conn)
    c.claim("b1#0", 0)
    s = reconcile(c)
    assert conn.execute("SELECT state FROM run_executions").fetchone()[0] == "interrupted_unknown"
    assert "b1#0" not in s["done"]


def test_crash_after_save_before_ledger_recovers_without_rerun(conn, tmp_path):
    """Goal 80 saved, crash before the decision and the ledger line: recovered, not executed again."""
    c = _campaign(conn)
    for i in range(1, 80):
        k = c.claim("g%d" % i, 0)
        c.saved(k, i)
        c.decide(k, "accept", [])
        append_line(str(tmp_path / "l.jsonl"), _line(dict(execution_key=k, goal_id=i, decision="accept")))
    k80 = c.claim("g80", 0)
    c.saved(k80, 80)                                   # crash here
    s = reconcile(c, classify=lambda r: ("accept", []))
    assert "g80" in s["done"] and len(s["done"]) == 80
    assert repair_ledger(str(tmp_path / "l.jsonl"), s["decided_rows"], _line) == 1
    assert len((tmp_path / "l.jsonl").read_text().splitlines()) == 80


def test_crash_after_ledger_before_state_gives_one_row(conn, tmp_path):
    c = _campaign(conn)
    k = c.claim("g1", 0)
    c.saved(k, 1)
    c.decide(k, "accept", [])
    led = str(tmp_path / "l.jsonl")
    append_line(led, _line(dict(execution_key=k, goal_id=1, decision="accept")))
    s = reconcile(c)
    assert repair_ledger(led, s["decided_rows"], _line) == 0
    assert len(Path(led).read_text().splitlines()) == 1


def test_partial_last_line_dropped_and_rebuilt(conn, tmp_path):
    c = _campaign(conn)
    k = c.claim("g1", 0)
    c.saved(k, 1)
    c.decide(k, "accept", [])
    led = tmp_path / "l.jsonl"
    led.write_text('{"execution_key": "c1|-|g1|0", "goal')   # cut by a crash
    s = reconcile(c)
    assert repair_ledger(str(led), s["decided_rows"], _line) == 1
    assert [json.loads(x)["execution_key"] for x in led.read_text().splitlines()] == [k]


def test_rerun_then_accept(conn):
    c = _campaign(conn)
    k0 = c.claim("g1", 0)
    c.saved(k0, 1)
    c.decide(k0, "rerun", ["INVALID"])
    assert reconcile(c)["rerun_next"] == {"g1": 1}
    k1 = c.claim("g1", 1)
    c.saved(k1, 2)
    c.decide(k1, "accept", [])
    s = reconcile(c)
    assert s["done"] == {"g1"} and s["rerun_next"] == {}


def test_interrupted_session_replayed_earlier_sessions_complete(conn):
    """Crash in session 4: sessions 1-3 complete; session 4 replayed from its first goal."""
    c = _campaign(conn, {"recording": "continuous", "gate": "thermal", "session_goals": 2})
    for idx in (1, 2, 3, 4):
        a = c.open_session(idx)
        for j in range(2):
            k = c.claim("g%d_%d" % (idx, j), 0, a, idx)
            c.saved(k, idx * 10 + j)
            c.decide(k, "accept", [])
        if idx < 4:
            c.close_session(a)                         # session 4 crashed before its recording closed
    s = reconcile(c)
    assert s["complete_sessions"] == [1, 2, 3] and s["replay_sessions"] == [4]
    assert "g4_0" not in s["done"] and "g3_1" in s["done"]


def test_resume_refuses_changed_file_or_settings(conn):
    c = _campaign(conn)
    c.claim("g1", 0)
    _campaign(conn).check_resume()
    with pytest.raises(CampaignError):
        _campaign(conn, sha="other").check_resume()
    with pytest.raises(CampaignError):
        _campaign(conn, settings={"recording": "continuous", "gate": "idle", "session_goals": 50}).check_resume()


def test_cut_sessions():
    ids = ["g%d" % i for i in range(120)]
    assert [len(s) for s in cut_sessions(ids, 50)] == [50, 50, 20]
    assert len(cut_sessions(ids, 50, single_session=True)) == 1
    assert [len(s) for s in cut_sessions(ids, 50, block_size=5)] == [50, 50, 20]
    with pytest.raises(CampaignError):
        cut_sessions(ids, 50, block_size=7)


def test_one_runner_per_campaign(tmp_path):
    with CampaignLock(str(tmp_path), "c1"):
        with pytest.raises(CampaignError):
            with CampaignLock(str(tmp_path), "c1"):
                pass
    with CampaignLock(str(tmp_path), "c1"):           # released after the first runner ended
        pass
