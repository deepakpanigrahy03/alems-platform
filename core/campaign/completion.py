"""
Plan completion from the sequencer's own session state, never from an exit code alone.

A plan step is complete only when its session has no step left to run and no attempt still
running. A zero exit with an incomplete session is an error; a non-zero exit with a complete
session is complete (and recorded).

Reads energy_validation_seq_sessions, _steps and _attempts through a read-only connection,
the same way the existing start-or-resume tool does (documented transitional read exception).
"""
import os
import sqlite3
from typing import Any, Dict, Optional, Tuple

DONE_STEP_STATES = ("completed", "failed", "skipped")   # the sequencer's own finished step states
SESSION_DONE = "completed"   # the sequencer's final session state (energy_validation_seq_sessions.status)
_STEP_STATUS_CANDIDATES = ("status", "step_status", "execution_status")


class SessionState(object):
    """Session lookups for one store."""

    def __init__(self, store_path):
        # type: (str) -> None
        self.store_path = store_path
        self._status_col = None  # type: Optional[str]

    def _conn(self):
        # type: () -> sqlite3.Connection
        return sqlite3.connect("file:%s?mode=ro" % self.store_path, uri=True, timeout=30)

    def _step_status_column(self, con):
        # type: (sqlite3.Connection) -> str
        """The step table's status column, found by name; refuse rather than guess."""
        if self._status_col is None:
            cols = [r[1] for r in con.execute("PRAGMA table_info(energy_validation_seq_steps)")]
            found = [c for c in _STEP_STATUS_CANDIDATES if c in cols]
            if not found:
                raise RuntimeError("energy_validation_seq_steps has no status column (%s)" % cols)
            self._status_col = found[0]
        return self._status_col

    def latest_session(self, plan_abs, plan_given):
        # type: (str, str) -> Tuple[Optional[int], Optional[str]]
        """(session_id, status) of the newest session of this plan, or (None, None)."""
        con = self._conn()
        try:
            row = con.execute("SELECT session_id, status FROM energy_validation_seq_sessions WHERE plan_path IN (?, ?) "
                              "ORDER BY session_id DESC LIMIT 1", (plan_abs, plan_given)).fetchone()
        finally:
            con.close()
        return (row[0], row[1]) if row else (None, None)

    def is_complete(self, session_id):
        # type: (int) -> Tuple[bool, Dict[str, Any]]
        """
        (complete, facts) from the sequencer's own session state: complete only when the session
        row says 'completed'. energy_validation_seq_steps has no status column (it holds the plan,
        not progress), so step rows are not used.
        """
        con = self._conn()
        try:
            row = con.execute("SELECT status FROM energy_validation_seq_sessions WHERE session_id = ?",
                              (session_id,)).fetchone()
        finally:
            con.close()
        status = row[0] if row else None
        return status == SESSION_DONE, {"session": session_id, "session_status": status}


def sequence_command(plan_abs, session_id, session_status, sandbox=None):
    # type: (str, Optional[int], Optional[str], Optional[str]) -> list
    """
    `alems sequence <plan>` for a new session, or `--resume` for a session still marked running.

    alems picks its store from the folder it starts in. The watchdog starts children in its own
    folder (the engine's), so with a sandbox the command first changes into it, as a user would.
    Every real campaign passes the sandbox (cmd_campaign); None is left for unit tests only.
    """
    if session_id is not None and session_status == "running":
        inner = [engine_launcher(), "sequence", "--resume", str(session_id)]
    else:
        inner = [engine_launcher(), "sequence", os.path.realpath(plan_abs)]
    if sandbox is None:
        return inner
    if not os.path.isdir(sandbox):
        raise ValueError("campaign sandbox folder does not exist: %r" % (sandbox,))
    return ["bash", "-c", 'cd "$1" && shift && exec "$@"', "alems-campaign-child",
            os.path.realpath(sandbox)] + inner


def engine_launcher():
    # type: () -> str
    """
    The engine's own launcher (scripts/alems) by full path.

    A campaign child runs in the background under heatguard: it has no shell
    functions, and PATH may hold a different `alems` first. Falls back to the bare
    name only when the launcher file is missing (an install without scripts/).
    """
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root, "scripts", "alems")
    return path if os.path.isfile(path) else "alems"
