"""
core/attribution/run_context.py: run and goal context filled after each run (SPEC 46.18d).

Run manifest (runs.engine_name, engine_version, model_precision, serving_config_hash, tracing_mode,
stub_snapshot_sha256) from the serving engine's provenance JSON written by serve_llm.sh / serve_sglang.sh;
goal context (goal_execution.previous_goal_id, inter_goal_pause_s, pre_goal_idle_temp_c) and
v_goal_attempt.lead_in_s (B6: the part of the goal window before its run started).

Only NULL fields are filled; nothing is guessed (model_revision stays NULL: engines do not record it).
Never raises into the run path. Python 3.9 compatible.
"""

from __future__ import annotations

import glob
import json
import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

PROVENANCE_GLOB = os.environ.get("ALEMS_SERVE_PROVENANCE_GLOB", "/opt/ai-stack/logs/serve_*.json")


def _utc_ns(iso: Optional[str]) -> Optional[int]:
    """ISO UTC time (2026-12-18T01:51:45Z) to ns; None when absent or malformed."""
    if not iso:
        return None
    from datetime import datetime, timezone
    try:
        dt = datetime.strptime(iso.rstrip("Z").split(".")[0], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1e9)
    except ValueError:
        return None


def provenance_for(model_name: Optional[str], run_start_ns: Optional[int], pattern: str = PROVENANCE_GLOB):
    """The latest provenance record for this served model created before the run started; None if none."""
    best = None
    for path in glob.glob(pattern):
        try:
            with open(path) as fh:
                p = json.load(fh)
        except (OSError, ValueError):
            continue
        t = _utc_ns(p.get("created_utc"))
        if p.get("served_model_name") != model_name or t is None:
            continue
        if run_start_ns is not None and t > run_start_ns:
            continue
        if best is None or t > best[0]:
            best = (t, p)
    return best[1] if best else None


def manifest_fields(p: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Run manifest columns from one provenance record (all None when there is none)."""
    if not p:
        return {}
    cmd = p.get("command") or []
    tracing = ("otel_detailed" if "--collect-detailed-traces" in cmd
               else "otel" if "--otlp-traces-endpoint" in cmd else "off")
    return {"engine_name": p.get("engine"), "engine_version": p.get("engine_version"),
            "model_precision": (p.get("settings") or {}).get("dtype"),
            "serving_config_hash": p.get("command_sha256"), "tracing_mode": tracing}


LOCAL_PROVIDERS = ("llama_cpp",)   # plus every provider id ending in _local


def is_local_provider(provider: Optional[str]) -> bool:
    """True for providers served on this host (vllm_local, sglang_local, llama_cpp)."""
    p = (provider or "").lower()
    return p.endswith("_local") or p in LOCAL_PROVIDERS


def _conn_writer(db):
    """(connection, writer, needs_commit): DatabaseManager keeps the adapter in .db (as in engine_timing)."""
    layers = [db, getattr(db, "db", None)]
    conn = next((getattr(o, "conn") for o in layers if o is not None and hasattr(o, "conn")), None)
    writer = next((w for o in layers if o is not None
                   for w in (getattr(o, "_writer", None), getattr(o, "writer", None))
                   if w is not None and hasattr(w, "execute")), None)
    return conn, (writer or conn), writer is None


def _fill_manifest(conn, w, run_id: int) -> int:
    """Fill NULL manifest columns of one run; returns the number of columns written."""
    r = conn.execute("SELECT r.start_time_ns, (SELECT li.model_name FROM llm_interactions li WHERE li.run_id = r.run_id "
                     "AND li.model_name IS NOT NULL LIMIT 1), (SELECT li.provider FROM llm_interactions li "
                     "WHERE li.run_id = r.run_id AND li.provider IS NOT NULL LIMIT 1) FROM runs r WHERE r.run_id = ?",
                     (run_id,)).fetchone()
    if not r:
        return 0
    # the provenance files describe engines served on this host only; a remote provider gets none
    f = manifest_fields(provenance_for(r[1], r[0])) if is_local_provider(r[2]) else {}
    fv = os.environ.get("ALEMS_FIXTURE_VERSION")
    if fv and fv != "live":
        f["stub_snapshot_sha256"] = fv
    n = 0
    for col, val in f.items():
        if val is not None:
            w.execute("UPDATE runs SET %s = ? WHERE run_id = ? AND %s IS NULL" % (col, col), (val, run_id))
            n += 1
    return n


def _fill_goals(conn, w, run_id: int) -> int:
    """Goal context and attempt lead in for the goals this run belongs to; returns goals touched."""
    rows = conn.execute("SELECT a.attempt_id, a.goal_id, a.started_at_ns, g.exp_id, r.start_time_ns, r.start_temp_c "
                        "FROM v_goal_attempt a JOIN goal_execution g ON g.goal_id = a.goal_id "
                        "JOIN runs r ON r.run_id = a.run_id WHERE a.run_id = ?", (run_id,)).fetchall()
    for attempt_id, goal_id, a_start, exp_id, r_start, temp in rows:
        if a_start is not None and r_start is not None:
            # B6: the goal window may open before its run; the lead in is that part, never negative
            w.execute("UPDATE goal_attempt SET lead_in_s = ? WHERE attempt_id = ? AND lead_in_s IS NULL",
                      (max(0, r_start - a_start) / 1e9, attempt_id))
        g_start = conn.execute("SELECT MIN(started_at_ns) FROM v_goal_attempt WHERE goal_id = ?", (goal_id,)).fetchone()[0]
        prev = None
        if g_start is not None and exp_id is not None:
            prev = conn.execute("SELECT a.goal_id, MAX(a.finished_at_ns) FROM v_goal_attempt a "
                                "JOIN goal_execution g ON g.goal_id = a.goal_id WHERE g.exp_id = ? AND a.goal_id <> ? "
                                "AND a.finished_at_ns <= ? GROUP BY a.goal_id ORDER BY 2 DESC LIMIT 1",
                                (exp_id, goal_id, g_start)).fetchone()
        w.execute("UPDATE goal_execution SET previous_goal_id = COALESCE(previous_goal_id, ?), "
                  "inter_goal_pause_s = COALESCE(inter_goal_pause_s, ?), "
                  "pre_goal_idle_temp_c = COALESCE(pre_goal_idle_temp_c, ?) WHERE goal_id = ?",
                  (prev[0] if prev else None, (g_start - prev[1]) / 1e9 if prev else None, temp, goal_id))
    return len(rows)


def fill_run_context(db, run_id: int) -> Dict[str, int]:
    """Manifest and goal context for one run. Never raises."""
    try:
        conn, w, commit = _conn_writer(db)
        if conn is None:
            return {}
        out = {"manifest_cols": _fill_manifest(conn, w, run_id), "goals": _fill_goals(conn, w, run_id)}
        if commit:
            conn.commit()
        return out
    except Exception as exc:
        logger.warning("run_context: run %s not filled: %s", run_id, exc)
        return {}
