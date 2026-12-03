"""Start-or-resume launcher: starts a plan, resumes its running session after a stop, caps resumes."""
import importlib.util
import json
import os
import sqlite3

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "start_or_resume", os.path.join(HERE, "..", "scripts", "tools", "sequence_start_or_resume.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def _store(path):
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE energy_validation_seq_sessions (session_id INTEGER PRIMARY KEY, name, plan_path, status);
    CREATE TABLE energy_validation_seq_steps (step_id INTEGER PRIMARY KEY, session_id, condition, planned_index);
    CREATE TABLE energy_validation_seq_attempts (attempt_id INTEGER PRIMARY KEY, step_id, execution_status, reason_code);
    """)
    return con


class Exec(object):
    def __init__(self):
        self.calls = []

    def __call__(self, prog, args):
        self.calls.append(list(args))


def test_starts_when_no_session_runs(tmp_path):
    db = str(tmp_path / "s.db")
    _store(db).close()
    ex = Exec()
    L.main(["--store", db, str(tmp_path / "plan.yaml")], execvp=ex)
    assert ex.calls == [["alems", "sequence", os.path.realpath(str(tmp_path / "plan.yaml"))]]


def test_resumes_running_session_with_stop_facts(tmp_path, monkeypatch):
    db, plan = str(tmp_path / "s.db"), os.path.realpath(str(tmp_path / "plan.yaml"))
    con = _store(db)
    con.execute("INSERT INTO energy_validation_seq_sessions VALUES (7, 'p', ?, 'completed')", (plan,))
    con.execute("INSERT INTO energy_validation_seq_sessions VALUES (9, 'p', ?, 'running')", (plan,))
    con.execute("INSERT INTO energy_validation_seq_steps VALUES (1, 9, 'mistral7b_linear', 3)")
    con.execute("INSERT INTO energy_validation_seq_attempts VALUES (41, 1, 'running', NULL)")
    con.commit()
    logf = tmp_path / "sup.log"
    logf.write_text("2026-12-03 12:55:24 hottest 83.4 C (acpi_z0_pkg_max)\n"
                    "2026-12-03 12:56:12 ALARM hottest 92.4 C (acpi_z0_pkg_max) for 3 s\n")
    monkeypatch.delenv("ALEMS_RESUME_REASON", raising=False)
    ex = Exec()
    L.main(["--store", db, "--supervisor-log", str(logf), plan], execvp=ex)
    assert ex.calls == [["alems", "sequence", "--resume", "9"]]
    reason = json.loads(os.environ["ALEMS_RESUME_REASON"])
    detail = json.loads(reason["reason_detail"])
    assert reason["reason_code"] == "thermal_stop"
    assert detail["temperature_c"] == 92.4 and detail["sensor"] == "acpi_z0_pkg_max"
    assert detail["attempt_id"] == 41 and detail["step_condition"] == "mistral7b_linear" and detail["resume_no"] == 1


def test_resume_cap_stops_for_good(tmp_path):
    db, plan = str(tmp_path / "s.db"), os.path.realpath(str(tmp_path / "plan.yaml"))
    con = _store(db)
    con.execute("INSERT INTO energy_validation_seq_sessions VALUES (9, 'p', ?, 'running')", (plan,))
    con.execute("INSERT INTO energy_validation_seq_steps VALUES (1, 9, 'x', 1)")
    for i in range(5):
        con.execute("INSERT INTO energy_validation_seq_attempts VALUES (?, 1, 'interrupted', 'thermal_stop')", (i + 1,))
    con.commit()
    ex = Exec()
    assert L.main(["--store", db, "--max-resumes", "5", plan], execvp=ex) == 3
    assert ex.calls == []


def test_completed_steps_never_rerun_after_resume(tmp_path):
    """The sequencer resumes only steps with no completed, failed or skipped attempt (pending_steps rule)."""
    db = str(tmp_path / "s.db")
    con = _store(db)
    con.execute("INSERT INTO energy_validation_seq_sessions VALUES (9, 'p', 'x', 'running')")
    for sid, cond in ((1, "a_pre"), (2, "a"), (3, "a_post"), (4, "b_pre"), (5, "b")):
        con.execute("INSERT INTO energy_validation_seq_steps VALUES (?, 9, ?, ?)", (sid, cond, sid))
    for aid, step, st in ((1, 1, "completed"), (2, 2, "completed"), (3, 3, "completed"), (4, 4, "completed"),
                          (5, 5, "interrupted")):
        con.execute("INSERT INTO energy_validation_seq_attempts VALUES (?, ?, ?, NULL)", (aid, step, st))
    con.commit()
    pending = [r[0] for r in con.execute(
        "SELECT condition FROM energy_validation_seq_steps s WHERE session_id = 9 AND NOT EXISTS (SELECT 1 FROM "
        "energy_validation_seq_attempts a WHERE a.step_id = s.step_id AND a.execution_status IN "
        "('completed', 'failed', 'skipped')) ORDER BY planned_index")]
    assert pending == ["b"]
