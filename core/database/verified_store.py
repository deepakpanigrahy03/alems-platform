"""core/database/verified_store.py: writer for goal_attempt outcome fields (WCC-2, SPEC 46.18c2b)."""

import json
from typing import Any, Dict


def update_outcome(conn, attempt_id: int, out: Dict[str, Any]) -> int:
    """Set the six outcome columns where verified_correct is still NULL. Returns rows changed."""
    # 46.18c2d: outcome() names them verifier_version / verifier_evidence; the short names are kept as fallback
    ev = out.get("verifier_evidence", out.get("evidence"))
    cur = conn.execute(
        "UPDATE goal_attempt SET completed = ?, verified_correct = ?, infra_failure = ?, verifier_failure = ?, "
        "verifier_version = ?, verifier_evidence = ? WHERE attempt_id = ? AND verified_correct IS NULL",
        (out.get("completed"), out.get("verified_correct"), out.get("infra_failure"), out.get("verifier_failure"),
         out.get("verifier_version", out.get("version")), ev if (ev is None or isinstance(ev, str)) else json.dumps(ev), attempt_id))
    return cur.rowcount
