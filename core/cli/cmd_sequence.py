"""
core/cli/cmd_sequence.py: `alems sequence <plan.yaml> [--dry-run] [--seed N]`
and `alems sequence --resume SESSION_ID`.

Dry run resolves and validates the plan and prints the effective settings,
the realised order and the required step kinds, without starting any load
or writing the store.
"""

import argparse
import json
import logging
import sys
from typing import List

logger = logging.getLogger(__name__)


def _args(argv):
    # type: (List[str]) -> argparse.Namespace
    p = argparse.ArgumentParser(prog="alems sequence")
    p.add_argument("plan", nargs="?", help="step plan YAML")
    p.add_argument("--dry-run", action="store_true", help="validate and print, run nothing")
    p.add_argument("--seed", type=int, default=None, help="override the plan seed")
    p.add_argument("--resume", type=int, default=None, metavar="SESSION_ID")
    p.add_argument("--kernel-pass", type=int, default=None, metavar="SESSION_ID",
                   help="after a session: one Nsight Compute pass per kernel_rw condition")
    return p.parse_args(argv)


def _dry_run(plan):
    """Print effective settings and the materialised order."""
    from core.sequencer import plan as plan_mod
    steps = plan_mod.materialize(plan)
    print(json.dumps({k: plan[k] for k in ("name", "seed", "cycles", "settle_s", "baseline",
                                           "on_baseline_failure")}, indent=1, default=str))
    print("kinds required:", sorted({s["kind"] for s in steps}))
    for s in steps:
        print("%4d  cycle %d  %-10s %-9s %s" % (s["planned_index"], s["cycle_id"], s["role"], s["kind"],
                                               s["condition"]))
    return 0


def _open_store():
    """DatabaseManager of the resolved store (same path as `alems run`), its path and config loader."""
    from core.config_loader import ConfigLoader
    from core.database.manager import DatabaseManager
    from core.storage.resolver import resolve_store
    loader = ConfigLoader()   # same loader run_experiment.py builds
    db = DatabaseManager(loader.get_db_config())
    return db, resolve_store(), loader   # lock sits next to the resolved store


def _kernel_pass(session_id):
    """Characterise each kernel_rw condition of a finished session (plugin alems-plugin-pravaha)."""
    try:
        from alems_plugin_pravaha.kernel_characterize import characterize_session
    except ImportError:
        print("kernel characterisation needs alems-plugin-pravaha", file=sys.stderr)
        return 2
    db, _, _ = _open_store()
    rows = characterize_session(db.db.conn, session_id)
    for r in rows:
        print(json.dumps({k: r.get(k) for k in ("pass_id", "matched_run_id", "status", "reason", "kernel_count",
                                                 "read_bytes", "write_bytes", "agreement_status")}))
    if not rows:
        print("no completed kernel_rw treatment runs in session %s" % session_id, file=sys.stderr)
    return 0 if rows and all(r["status"] == "completed" for r in rows) else 1


def _with_integrity(run):
    """
    Run one sequencer session, then the automatic integrity report of every
    experiment it created (same function and setting as run_experiment).
    Reporting only: the session's exit code is returned unchanged.
    """
    from core.execution.tests.run_experiment import _auto_integrity, _max_exp_id
    floor = _max_exp_id()
    rc = run()
    _auto_integrity(floor)
    return rc


def handle_sequence(argv):
    # type: (List[str]) -> int
    """CLI entry; returns a process exit code."""
    from core.sequencer import plan as plan_mod
    from core.sequencer.kinds import all_kinds, validate_plan
    from core.sequencer.runner import Sequencer, acquire_lock, ResourceBusy
    a = _args(argv)
    if a.kernel_pass is not None:
        return _kernel_pass(a.kernel_pass)
    # One experiment per machine: the machine lock is shared with `alems campaign run`.
    from core.campaign.lock import hold_for_sequence
    _lock_refusal = None if (not a.plan and a.resume is None) else hold_for_sequence(
        dry_run=bool(getattr(a, "dry_run", False)))
    if _lock_refusal:
        print(_lock_refusal, file=sys.stderr)
        return 2
    if not a.plan and a.resume is None:
        print("usage: alems sequence <plan.yaml> [--dry-run] [--seed N] | --resume SESSION_ID", file=sys.stderr)
        return 2
    try:
        if a.resume is None:
            plan = plan_mod.load(a.plan, tuple(all_kinds()), a.seed)
            errors = validate_plan(plan)
            if errors:
                raise plan_mod.PlanError("; ".join(errors))
            if a.dry_run:
                return _dry_run(plan)
        db, store_path, loader = _open_store()
        lock = acquire_lock(store_path)
        seq = Sequencer(db, loader)
        if a.resume is not None:
            row = db.db.conn.execute("SELECT resolved_plan_json FROM energy_validation_seq_sessions "
                                     "WHERE session_id = ?", (a.resume,)).fetchone()
            if not row:
                print("no session %s" % a.resume, file=sys.stderr)
                return 2
            code = _with_integrity(lambda: seq.resume(a.resume, json.loads(row[0])))
            return _treatment_gate(db, a.resume, code)
        code = _with_integrity(lambda: seq.start(plan))
        return _treatment_gate(db, _latest_session_id(db), code)
    except plan_mod.PlanError as exc:
        print("plan error: %s" % exc, file=sys.stderr)
        return 2
    except ResourceBusy as exc:
        print("busy: %s" % exc, file=sys.stderr)
        return 3


def _latest_session_id(db):
    """Newest sequencer session; safe because the store lock allows one session at a time."""
    row = db.db.conn.execute(
        "SELECT session_id FROM energy_validation_seq_sessions ORDER BY session_id DESC LIMIT 1").fetchone()
    return row[0] if row else None


def _treatment_gate(db, session_id, code):
    """
    Turn a clean exit into exit 4 when no treatment step completed.

    Before this, a session whose every task was skipped (provider missing from the
    sandbox models.yaml, 2026-12-05) ended as completed with exit 0.

    Args:
        db: open store handle (db.db.conn).
        session_id: session to check, or None.
        code: exit code from the sequencer.

    Returns:
        code unchanged unless it is 0 and no treatment step completed.
    """
    import logging
    if code != 0 or session_id is None:
        return code  # crashes, interrupts and busy keep their own codes
    rows = db.db.conn.execute(
        "SELECT a.execution_status, COALESCE(a.reason_code, ''), COUNT(*) "
        "FROM energy_validation_seq_steps s JOIN energy_validation_seq_attempts a USING(step_id) "
        "WHERE s.session_id = ? AND s.role = 'treatment' GROUP BY 1, 2", (session_id,)).fetchall()
    if any(r[0] == "completed" for r in rows):
        return code
    summary = ", ".join("%s/%s x%d" % (r[0], r[1] or "-", r[2]) for r in rows) or "no treatment attempts"
    logging.getLogger(__name__).error(
        "sequence session %s: no treatment step completed (%s); exit 4", session_id, summary)
    print("error: session %s: no treatment step completed (%s)" % (session_id, summary), file=sys.stderr)
    return 4
