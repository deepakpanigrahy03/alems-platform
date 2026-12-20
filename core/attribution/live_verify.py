"""
core/attribution/live_verify.py: verified outcome fields at goal end (SPEC 46.18c2b, moved 46.18c2c).

Called at the end of goal_tracker.finish_goal, the one place every entry path passes once the winning
attempt is known. A goal whose task has a verifier rule (bfcl_state, code_exec, code_or_formula in
config/rescore_rules.json) gets completed, verified_correct, infra_failure, verifier_failure,
verifier_version and verifier_evidence on its winning attempt, or on its last attempt when none won,
by the same _verify that alems rescore uses. Tasks without a verifier rule keep NULL until rescore.
Fills only NULLs; never raises into the run path. Python 3.9 compatible.
"""

import json
import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

RULES = os.path.join("config", "rescore_rules.json")
VERIFIER_TYPES = ("bfcl_state", "code_exec", "code_or_formula", "fixture_check", "grounded_check")
# 46.18c2d: a linear attempt is one model call without tools, so a tool calling verifier does not apply to it
NOT_FOR_LINEAR = ("bfcl_state", "fixture_check", "grounded_check")   # 46.18c3: tool tasks too
SQL_GOAL = ("SELECT e.goal_id, e.task_id, e.winning_run_id, "
            "COALESCE((SELECT a.attempt_id FROM v_goal_attempt a WHERE a.goal_id = e.goal_id AND a.is_winning = 1 LIMIT 1), "
            "(SELECT a.attempt_id FROM v_goal_attempt a WHERE a.goal_id = e.goal_id ORDER BY a.attempt_number DESC LIMIT 1)) "
            ", e.workflow_type FROM goal_execution e WHERE e.goal_id = ?")


def fill_goal(conn, goal_id: int, rules_path: Optional[str] = None) -> int:
    """Write the outcome fields for one finished goal. Returns attempts written (0 or 1)."""
    try:
        from core.attribution import rescore as rs
        from core.cli import cmd_rescore as cr
        from core.database.verified_store import update_outcome
        r = conn.execute(SQL_GOAL, (goal_id,)).fetchone()
        if not r or r[3] is None:
            return 0
        with open(rules_path or RULES) as fh:
            rule = rs.rule_for(r[1] or "", json.load(fh))
        if rule is None or rule.get("type") not in VERIFIER_TYPES:
            return 0
        if rule["type"] in NOT_FOR_LINEAR and r[4] == "linear":
            return 0                    # not applicable: all fields stay NULL
        g = {"goal_id": r[0], "task_id": r[1], "winning_run_id": r[2], "attempt_id": r[3], "workflow_type": r[4]}
        n = update_outcome(conn, r[3], cr._verify(conn, g, rule))
        conn.commit()
        return n
    except Exception as exc:  # the goal is already saved; rescore can fill these later
        logger.warning("live_verify.fill_goal(goal_id=%s) failed: %s", goal_id, exc)
        return 0
