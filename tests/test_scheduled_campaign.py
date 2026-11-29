"""
Scheduler goals with campaign records (core/execution/scheduled_runner.run_item): every execution
claimed, saved and decided; decided goals skipped; a rerun continues at the next index.
"""
import json
import sqlite3

import pytest

from core.database.schema import CREATE_RUN_EXECUTIONS
from core.execution import campaign as cmp
from core.execution import scheduled_runner as sr


class _Writer(object):
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.execute(sql, params or ())
        self.conn.commit()


class _Runner(object):
    """Fake scheduled runner: goals return ids in order; validity codes from a script."""

    def __init__(self, conn, codes):
        self.conn, self.codes, self.calls, self.next_id = conn, list(codes), 0, 0
        self.profile = {"isolation": {"level": "test"}, "validity": {"reruns": 1}}
        self.sched = {"seeds": {}, "tasks": {"t": {"stratum": "s"}}}

    def run_goal(self, g):
        self.calls += 1
        self.next_id += 1
        return {"goal_id": self.next_id, "goal_key": "k", "wall_s": 1.0, "cache_metrics_after": None,
                "baseline_runs": [], "prepare": {}, "attempt_meta": {}, "decisions": {}}

    def energy_ok(self, goal_id):
        return True

    def classify(self, conn, goal_id, g, prepare, meta):
        return {"codes": self.codes.pop(0) if self.codes else [], "detail": {}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(sr, "idle_check", lambda iso: {"ok": True})
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY)")
    conn.executemany("INSERT INTO goal_execution (goal_id) VALUES (?)", [(i,) for i in range(1, 50)])
    conn.executescript(CREATE_RUN_EXECUTIONS)
    camp = cmp.Campaign(cmp.ExecutionStore(lambda: _Writer(conn), conn), "c1", None, "sha", {"recording": "off"})
    item = {"id": "blk1", "position": 0, "goals": [{"task": "t", "policy": "A"}, {"task": "t", "policy": "B"}]}
    return conn, camp, item, str(tmp_path / "ledger.jsonl")


def test_invalid_then_valid_gives_rerun_then_accept(setup):
    conn, camp, item, led = setup
    r = _Runner(conn, [["BAD"], [], []])
    sr.run_item(r, item, led, {"campaign_id": "c1"}, camp, cmp.reconcile(camp))
    rows = conn.execute("SELECT logical_goal_id, rerun_index, state, decision FROM run_executions "
                        "ORDER BY claimed_utc_ns, execution_key").fetchall()
    assert rows == [("blk1#0", 0, "decided", "rerun"), ("blk1#0", 1, "decided", "accept"),
                    ("blk1#1", 0, "decided", "accept")]
    lines = [json.loads(x) for x in open(led)]
    assert [l["decision"] for l in lines] == ["rerun", "accept", "accept"]
    assert all(l["execution_key"] and l["campaign_id"] == "c1" for l in lines)


def test_decided_goals_skipped_on_resume(setup):
    conn, camp, item, led = setup
    r = _Runner(conn, [])
    sr.run_item(r, item, led, {}, camp, cmp.reconcile(camp))
    r2 = _Runner(conn, [])
    sr.run_item(r2, item, led, {}, camp, cmp.reconcile(camp))
    assert r2.calls == 0


def test_without_campaign_behaves_as_before(setup):
    conn, _camp, item, led = setup
    r = _Runner(conn, [])
    sr.run_item(r, item, led, {})
    assert r.calls == 2
    assert conn.execute("SELECT COUNT(*) FROM run_executions").fetchone()[0] == 0
