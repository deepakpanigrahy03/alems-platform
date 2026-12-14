"""
QCC-2: every goal's answer is stored before any scoring decision (fix Dec 13, 2026).

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0
"""
import sqlite3

from core.execution.experiment_runner import _capture_goal_output, _response_text


def _conn():
    c = sqlite3.connect(":memory:")
    c.executescript("""
        CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, run_id INTEGER, outcome TEXT);
        CREATE TABLE goal_output (goal_id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, attempt_id INTEGER NOT NULL,
            output_text TEXT, output_type TEXT NOT NULL DEFAULT 'answer', capture_method TEXT NOT NULL DEFAULT 'forward',
            step_index INTEGER, captured_at TEXT);
    """)
    return c


def test_first_success_is_stored_as_answer():
    c = _conn()
    c.executemany("INSERT INTO goal_attempt VALUES (?,?,?,?)", [(1, 9, 101, "failure"), (2, 9, 102, "success"), (3, 9, 103, "success")])
    _capture_goal_output(c, 9, "42")
    assert c.execute("SELECT attempt_id, run_id, output_text, output_type FROM goal_output").fetchall() == [(2, 102, "42", "answer")]


def test_no_success_stores_last_attempt_as_failure():
    c = _conn()
    c.executemany("INSERT INTO goal_attempt VALUES (?,?,?,?)", [(1, 9, 101, "failure"), (2, 9, 102, "timeout")])
    _capture_goal_output(c, 9, "partial")
    assert c.execute("SELECT attempt_id, output_type FROM goal_output").fetchall() == [(2, "failure")]


def test_empty_text_is_typed_empty_not_skipped():
    c = _conn()
    c.execute("INSERT INTO goal_attempt VALUES (1, 9, 101, 'success')")
    _capture_goal_output(c, 9, "")
    assert c.execute("SELECT output_type FROM goal_output").fetchone() == ("empty",)


def test_second_call_keeps_the_first_row():
    c = _conn()
    c.execute("INSERT INTO goal_attempt VALUES (1, 9, 101, 'success')")
    _capture_goal_output(c, 9, "first")
    _capture_goal_output(c, 9, "second")
    assert c.execute("SELECT output_text FROM goal_output").fetchall() == [("first",)]


def test_no_attempt_stores_nothing_and_does_not_raise():
    c = _conn()
    _capture_goal_output(c, 9, "x")
    assert c.execute("SELECT COUNT(*) FROM goal_output").fetchone() == (0,)


def test_response_text_reads_the_scorer_keys():
    assert _response_text({"execution": {"response": "a"}}) == "a"
    assert _response_text({"response": "b"}) == "b"
    assert _response_text({}) == ""
