"""46.18 v151/v152: abort_reason, v_goal_attempt as the single exclusion point,
resume closes interrupted attempts. Runs on a small store holding goal_attempt
and every table and view that references it (prod definitions)."""
import importlib.util
import json
import re
import sqlite3
from pathlib import Path

import pytest

REPO = Path(__file__).resolve()
while not (REPO / "scripts/tools/alems_migrate.py").exists():
    REPO = REPO.parent
spec = importlib.util.spec_from_file_location("alems_migrate_v151", REPO / "scripts/tools/alems_migrate.py")
mig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mig)
MIG = REPO / "migrations" / "schema"
V151 = MIG / "v151_goal_attempt_abort_reason.sql"
V152 = MIG / "v152_goal_attempt_analysis_view.sql"
ORIG_VIEWS = json.loads((Path(__file__).parent / "data_46_18v151_views.json").read_text())

GOAL_ATTEMPT = """CREATE TABLE goal_attempt (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id INTEGER NOT NULL, run_id INTEGER NOT NULL,
    attempt_number INTEGER NOT NULL DEFAULT 1, is_winning INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL CHECK(outcome IN ('success','failure','hallucination','timeout','context_overflow','api_error')),
    failure_cause TEXT, energy_uj INTEGER, orchestration_uj INTEGER, compute_uj INTEGER,
    normalized_score REAL, pass_fail INTEGER,
    status TEXT NOT NULL DEFAULT 'running' CHECK(status IN ('running','success','failed','cancelled','timeout','crashed')),
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, finished_at TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    started_at_ns INTEGER, finished_at_ns INTEGER, verified_correct INTEGER,
    UNIQUE(goal_id, attempt_number),
    FOREIGN KEY (goal_id) REFERENCES goal_execution(goal_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id))"""

PARENTS = """
CREATE TABLE migration_history (id INTEGER PRIMARY KEY, version INTEGER, type TEXT, filename TEXT,
  checksum_sha256 TEXT, applied_at TEXT, tool_version TEXT, duration_ms INTEGER, status TEXT,
  hostname TEXT, machine_id TEXT, repo_commit TEXT, source TEXT, UNIQUE(version, type, source));
CREATE TABLE runs (run_id INTEGER PRIMARY KEY, x INTEGER);
CREATE TABLE experiments (exp_id INTEGER PRIMARY KEY, group_id TEXT, model_name TEXT, provider TEXT,
  is_valid INTEGER, experiment_type TEXT);
CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, exp_id INTEGER, previous_goal_id INTEGER,
  inter_goal_pause_s REAL, pre_goal_idle_temp_c REAL, workflow_type TEXT, total_energy_uj INTEGER,
  goal_type TEXT, difficulty_level TEXT, success INTEGER);
"""
CHILDREN = """
CREATE TABLE output_quality (id INTEGER PRIMARY KEY, attempt_id INTEGER REFERENCES goal_attempt(attempt_id),
  goal_id INTEGER, normalized_score REAL, metric_type TEXT, judge_method TEXT, score_method TEXT, judge_count INTEGER);
CREATE TABLE hallucination_events (id INTEGER PRIMARY KEY, attempt_id INTEGER REFERENCES goal_attempt(attempt_id),
  goal_id INTEGER, hallucination_type TEXT, wasted_energy_uj_real INTEGER);
CREATE TABLE tool_failure_events (id INTEGER PRIMARY KEY, attempt_id INTEGER REFERENCES goal_attempt(attempt_id),
  goal_id INTEGER, failure_type TEXT, wasted_energy_uj INTEGER);
"""


def _store(tmp_path, with_column=False):
    c = sqlite3.connect(tmp_path / "small.db", timeout=0.2)
    ga = GOAL_ATTEMPT
    if with_column:  # fresh install: schema.py already has the column
        ga = ga.replace("verified_correct INTEGER,", "verified_correct INTEGER, abort_reason TEXT,")
    c.executescript(PARENTS + ga + ";" + CHILDREN)
    for n, body in ORIG_VIEWS.items():
        c.execute(f"CREATE VIEW {n} AS {body}")
    c.executescript("""
    INSERT INTO runs VALUES (1,0),(2,0);
    INSERT INTO experiments VALUES (1,'g','m','p',1,'normal');
    INSERT INTO goal_execution VALUES (10,1,NULL,0,40,'agentic',100,'t','easy',1),(11,1,10,5,41,'agentic',100,'t','easy',0),
                                      (12,1,11,5,41,'agentic',100,'t','easy',0);
    """)
    c.execute("PRAGMA foreign_keys = OFF")
    c.executescript("""
    INSERT INTO goal_attempt (attempt_id, goal_id, run_id, attempt_number, is_winning, outcome, status, started_at_ns, finished_at_ns, energy_uj)
      VALUES (1,10,1,1,1,'success','success',100,200,5), (219,11,-1,1,0,'failure','running',300,NULL,7),
             (2417,12,-1,1,0,'failure','failed',400,450,0), (3,11,2,2,0,'failure','failed',500,600,9);
    INSERT INTO output_quality VALUES (1,1,10,1,'m','j','s',1),(2,219,11,1,'m','j','s',1);
    INSERT INTO hallucination_events VALUES (1,219,11,'h',3),(2,1,10,'h',1);
    INSERT INTO tool_failure_events VALUES (1,219,11,'tf',3);
    """)
    c.commit()
    c.execute("PRAGMA foreign_keys = ON")
    return c


def _migrate(c, tmp_path):
    mig.apply_one(c, V151, 151, "schema", "h", None, "x")
    mig.apply_one(c, V152, 152, "schema", "h", None, "x")


def test_migration_on_small_store(tmp_path):
    c = _store(tmp_path)
    n0 = c.execute("SELECT COUNT(*) FROM goal_attempt").fetchone()[0]
    _migrate(c, tmp_path)
    assert c.execute("SELECT COUNT(*) FROM goal_attempt").fetchone()[0] == n0
    assert c.execute("SELECT status, abort_reason FROM goal_attempt WHERE attempt_id=219").fetchone() == ("cancelled", "crash")
    # pre-run failure is a real failure: untouched
    assert c.execute("SELECT status, outcome, abort_reason FROM goal_attempt WHERE attempt_id=2417").fetchone() == ("failed", "failure", None)
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert [r[0] for r in c.execute("SELECT status FROM migration_history ORDER BY version")] == ["applied", "applied"]
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("UPDATE goal_attempt SET abort_reason='bogus' WHERE attempt_id=1")


def test_no_analysis_view_shows_an_aborted_attempt(tmp_path):
    c = _store(tmp_path)
    _migrate(c, tmp_path)
    assert 219 not in [r[0] for r in c.execute("SELECT attempt_id FROM v_goal_attempt")]
    views = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='view' AND sql LIKE '%goal_attempt%'")]
    assert set(ORIG_VIEWS) <= set(views)
    for v in views:
        sql = c.execute("SELECT sql FROM sqlite_master WHERE name=?", (v,)).fetchone()[0]
        if v != "v_goal_attempt":
            assert not re.search(r"\b(FROM|JOIN)\s+goal_attempt\b", sql), v
    assert 219 not in [r[0] for r in c.execute("SELECT attempt_id FROM v_runs_goal WHERE attempt_id IS NOT NULL")]
    assert 219 not in [r[0] for r in c.execute("SELECT attempt_id FROM v_quality_energy_frontier")]
    assert c.execute("SELECT SUM(event_count) FROM v_failure_energy_taxonomy").fetchone()[0] == 1
    assert c.execute("SELECT total_attempts FROM v_wasted_energy_per_success").fetchone()[0] == 3
    gaps = dict(c.execute("SELECT goal_id, gap_end_ns FROM v_inter_goal_windows"))
    assert gaps[11] == 500  # aborted attempt (started 300) no longer opens goal 11


def test_fresh_install_equals_migrated(tmp_path):
    c = _store(tmp_path, with_column=True)
    _migrate(c, tmp_path)  # v151 duplicate column: recorded applied; v152 still runs
    assert [r[0] for r in c.execute("SELECT status FROM migration_history ORDER BY version")] == ["applied", "applied"]
    assert c.execute("SELECT name FROM sqlite_master WHERE name='v_goal_attempt'").fetchone()


def test_resume_aborts_running_goal_attempts(tmp_path):
    import sys
    sys.path.insert(0, str(REPO))
    from core.execution.attempt_abort import abort_running_attempts, reason_from, store_connection
    c = _store(tmp_path)
    _migrate(c, tmp_path)
    c.execute("PRAGMA foreign_keys = OFF")
    c.execute("INSERT INTO goal_attempt (attempt_id, goal_id, run_id, attempt_number, outcome, status) VALUES (9,10,-1,2,'failure','running')")
    c.commit()
    assert reason_from({"reason_code": "resumed", "stop": "heat stop idle verified"}) == "heat_stop"
    assert reason_from({"reason_code": "resumed", "detail": "sensor loss"}) == "sensor_loss"
    assert reason_from({"reason_code": "keyboard_interrupt"}) == "killed"
    assert reason_from({"reason_code": "resumed"}) == "crash"
    class S: conn = c
    assert store_connection(S()) is c
    assert abort_running_attempts(c, "heat_stop") == 1
    assert c.execute("SELECT status, abort_reason FROM goal_attempt WHERE attempt_id=9").fetchone() == ("cancelled", "heat_stop")
    with pytest.raises(ValueError):
        abort_running_attempts(c, "nope")


WRITERS = {
    "core/database/schema.py", "core/execution/goal_tracker.py", "core/execution/goal_execution_manager.py",
    "core/execution/experiment_runner.py", "core/execution/run_persistence.py", "core/execution/scheduled_runner.py",
    "core/execution/session_plan.py", "core/execution/hallucination_detector.py", "core/execution/attempt_abort.py",
    "core/validation/persistence.py", "core/integrity/invariants.yaml",
    "scripts/etl/backfill_attempt_attribution.py", "scripts/test_exp_integrity.py",
    "scripts/validate_attempt_boundaries.py", "scripts/check_validators.py", "scripts/tools/audit/replay.py",
}
WRITER_DIRS = ("core/attribution/legacy_v1/",)


def test_only_writers_read_goal_attempt_directly():
    bad = []
    roots = [REPO / d for d in ("core", "scripts", "gui", "config")] + list(REPO.glob("alems-plugin-*"))
    for root in roots:
        for f in list(root.rglob("*.py")) + list(root.rglob("*.yaml")):
            rel = f.relative_to(REPO).as_posix()
            if "/tests/" in rel or rel.startswith(WRITER_DIRS) or rel in WRITERS or "site-packages" in rel:
                continue
            try:
                text = f.read_text(errors="ignore")
            except OSError:
                continue
            if re.search(r"\b(FROM|JOIN)\s+goal_attempt\b", text):
                bad.append(rel)
    assert not bad, "analysis code must read v_goal_attempt, not goal_attempt: %s" % bad
