"""
core/execution/pending_annotations.py: plugin annotations on the experiment runner path (SPEC 46.18c2c, EPS-1).

Plugin frameworks (bfcl_react) return pending_annotations for the attempt span, among them raf.scorer_output
(QCC-2). goal_execution_manager writes them from its run result; the experiment runner records the goal
after the run and gets no result, so the harness keeps the list of its last agentic run here and the
runner writes it onto the attempt span. One slot: run_experiment records each goal right after its run.
The manager path clears the slot after its own write, so nothing stale reaches a later goal.
"""

from typing import Any, List, Optional

_SLOT = {"items": None}   # type: dict


def stash(items: Optional[List[Any]]) -> None:
    """Keep the annotations of the agentic run that just ended (None clears)."""
    _SLOT["items"] = list(items) if items else None


def clear() -> None:
    _SLOT["items"] = None


def take() -> Optional[List[Any]]:
    """Return and clear the kept annotations."""
    items, _SLOT["items"] = _SLOT["items"], None
    return items


def flush_for_attempt(conn, goal_id: int, attempt_span_id: Optional[str]) -> int:
    """Write the kept annotations onto the attempt span of an agentic goal. Returns rows written."""
    row = conn.execute("SELECT workflow_type FROM goal_execution WHERE goal_id = ?", (goal_id,)).fetchone()
    if not row or row[0] != "agentic":
        return 0
    items = take()
    if not items or attempt_span_id is None:
        return 0
    from core.database.annotation_store import insert_annotations
    return insert_annotations(conn, [dict(a, span_id=attempt_span_id) for a in items])
