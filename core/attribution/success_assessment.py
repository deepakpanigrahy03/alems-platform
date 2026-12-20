"""
core/attribution/success_assessment.py: success of a goal under a declared criterion (a writer module: persistence_keys.yaml).

Author: Deepak Panigrahy
Date: 2026-12-04
Version: 1.0.0

Success is a judgment, not a fact. The facts stay as stored: completed (the goal
has a winning run, goal_execution.success, kept under its historical name),
pass_fail and normalized_score of the winning attempt (written by the scorers).
A criterion turns facts into goal_execution.success_assessed:
    completed   success = the goal completed
    pass_fail   success = the winning attempt passed the task's check
    score>=X    success = the winning attempt's normalized score is at least X
A goal that did not complete is not a success under any criterion (0).
A criterion whose fact is missing leaves success_assessed NULL (not assessed),
never 0 (MIC-1). The value is stored with its criterion and who assessed it
(runtime, or rescore:<version>), so a later rescore never overwrites silently.
"""

import logging
import re
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# Default criterion when neither the task nor the experiment declares one:
# success means a correct answer (the A-LEMS standard, EpSG).
DEFAULT_CRITERION = "pass_fail"
_SCORE_RULE = re.compile(r"^score>=([0-9]*\.?[0-9]+)$")


def criterion_value(criterion, completed, pass_fail, score):
    # type: (str, bool, Optional[int], Optional[float]) -> Optional[int]
    """1, 0 or None (not assessable) for one goal under a criterion; ValueError for an unknown one."""
    if criterion != "completed" and _SCORE_RULE.match(criterion) is None and criterion != "pass_fail":
        raise ValueError("unknown success criterion %r" % criterion)
    if not completed:
        return 0                              # no completed attempt: not a success under any criterion
    if criterion == "completed":
        return 1
    if criterion == "pass_fail":
        return None if pass_fail is None else int(bool(pass_fail))
    threshold = float(_SCORE_RULE.match(criterion).group(1))
    return None if score is None else int(score >= threshold)


def _facts(conn, goal_id):
    # type: (Any, int) -> Optional[Tuple[bool, Optional[int], Optional[float], Optional[str], Optional[int]]]
    """(completed, pass_fail, score, current criterion, current value) of one goal; None if absent."""
    row = conn.execute(
        "SELECT e.winning_run_id, a.pass_fail, a.normalized_score, e.success_criterion, e.success_assessed "
        "FROM goal_execution e LEFT JOIN v_goal_attempt a ON a.goal_id = e.goal_id AND a.is_winning = 1 "
        "WHERE e.goal_id = ?", (goal_id,)).fetchone()
    if row is None:
        return None
    return row[0] is not None, row[1], row[2], row[3], row[4]


def assess_success(conn, goal_id, criterion, assessed_by="runtime", reassess=False):
    # type: (Any, int, str, str, bool) -> Optional[int]
    """Write success_assessed, success_criterion and success_assessed_by together; return the value.

    An existing value under the same criterion is kept unless reassess is set: a rescore fills
    gaps and never overwrites a run time judgment silently.
    """
    facts = _facts(conn, goal_id)
    if facts is None:
        return None
    completed, pass_fail, score, old_criterion, old_value = facts
    if old_value is not None and old_criterion == criterion and not reassess:
        return old_value
    value = criterion_value(criterion, completed, pass_fail, score)
    conn.execute("UPDATE goal_execution SET success_assessed = ?, success_criterion = ?, success_assessed_by = ? "
                 "WHERE goal_id = ?", (value, criterion, assessed_by, goal_id))
    conn.commit()
    return value


def criterion_for(task_meta):
    # type: (Dict[str, Any]) -> str
    """The task's declared criterion (tasks.yaml success_criterion), else the default."""
    return (task_meta or {}).get("success_criterion") or DEFAULT_CRITERION


def assess_for_task(conn, goal_id, task_meta):
    # type: (Any, int, Dict[str, Any]) -> None
    """Run time assessment after scoring; never raises (a failure is logged, the value stays NULL)."""
    try:
        assess_success(conn, goal_id, criterion_for(task_meta), "runtime")
    except Exception as exc:
        logger.error("success assessment failed for goal_id=%s: %s", goal_id, exc)
