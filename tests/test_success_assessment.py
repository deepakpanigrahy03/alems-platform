"""
Test: goal success under a declared criterion (core/execution/success_assessment.py).

Author: Deepak Panigrahy
Date: 2026-12-04
Version: 1.0.0
"""

import sqlite3

import pytest

from core.attribution.success_assessment import assess_success, criterion_value


def _store():
    """Minimal goal tables with the v139 columns."""
    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, success INTEGER NOT NULL DEFAULT 0, "
        "winning_run_id INTEGER, success_assessed INTEGER, success_criterion TEXT, success_assessed_by TEXT);"
        "CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, is_winning INTEGER, "
        "pass_fail INTEGER, normalized_score REAL);"
        "INSERT INTO goal_execution (goal_id, success, winning_run_id) VALUES (1, 1, 10), (2, 1, 20), (3, 0, NULL), (4, 1, 40);"
        "INSERT INTO goal_attempt VALUES (1, 1, 1, 1, 0.9), (2, 2, 1, 0, 0.4), (3, 3, 0, NULL, NULL), (4, 4, 1, NULL, NULL);")
    return c


def _row(c, goal_id):
    return c.execute("SELECT success_assessed, success_criterion, success_assessed_by FROM goal_execution "
                     "WHERE goal_id = ?", (goal_id,)).fetchone()


def test_criteria_values():
    assert criterion_value("completed", True, None, None) == 1
    assert criterion_value("pass_fail", True, 0, None) == 0
    assert criterion_value("pass_fail", True, None, None) is None      # not checked: unknown, not 0
    assert criterion_value("score>=0.5", True, None, 0.5) == 1
    assert criterion_value("score>=0.5", True, None, 0.49) == 0
    assert criterion_value("pass_fail", False, None, None) == 0        # not completed: not a success
    with pytest.raises(ValueError):
        criterion_value("half right", True, 1, 1.0)


def test_runtime_then_rescore():
    c = _store()
    assert assess_success(c, 1, "pass_fail") == 1
    assert assess_success(c, 2, "pass_fail") == 0
    assert assess_success(c, 3, "pass_fail") == 0
    assert assess_success(c, 4, "pass_fail") is None
    assert _row(c, 4) == (None, "pass_fail", "runtime")
    # a rescore fills the gap, keeps the run time value elsewhere unless asked
    c.execute("UPDATE goal_attempt SET pass_fail = 1 WHERE goal_id = 4")
    assert assess_success(c, 4, "pass_fail", "rescore:test") == 1
    c.execute("UPDATE goal_attempt SET pass_fail = 1 WHERE goal_id = 2")
    assert assess_success(c, 2, "pass_fail", "rescore:test") == 0
    assert assess_success(c, 2, "pass_fail", "rescore:test", reassess=True) == 1
    assert _row(c, 2) == (1, "pass_fail", "rescore:test")
    # another criterion on the same facts
    assert assess_success(c, 2, "completed", "rescore:test") == 1
