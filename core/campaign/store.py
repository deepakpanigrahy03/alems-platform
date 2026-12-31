"""
Idempotent ingest of the campaign journal into the store (campaign_runs, campaign_events).

All writes go through the store writer (an object with execute(), or a factory returning a
writer to use in a with block, as in core.execution.campaign.ExecutionStore). Ingest can be
repeated any number of times: events are keyed by (campaign_run_id, seq) and inserted with
INSERT OR IGNORE, so a store that was unavailable during a stop catches up later.
"""
import json
from typing import Any, Dict, List, Optional

EVENT_COLS = ("campaign_run_id", "seq", "step_id", "kind", "check_name", "reason", "raw_json",
              "initiated_by", "exit_status", "session_id", "attempt_id", "watchdog_id", "watchdog_seq",
              "command_id", "mono_ns", "wall_ns")
RUN_COLS = ("campaign_run_id", "campaign_name", "definition_sha256", "snapshot_path", "snapshot_sha256",
            "machine_profile", "protection_status", "dropped_checks_json", "flags_json",
            "start_wall_ns", "end_wall_ns", "final_state")

# Fields that have their own column; everything else in a journal record goes to raw_json.
_COLUMN_FIELDS = set(EVENT_COLS) | {"check"}


def event_row(rec):
    # type: (Dict[str, Any]) -> tuple
    """Map one journal record to a campaign_events row (missing values stay NULL)."""
    extra = {k: v for k, v in rec.items() if k not in _COLUMN_FIELDS}
    row = dict(rec, check_name=rec.get("check"), raw_json=json.dumps(extra, sort_keys=True, default=str))
    return tuple(row.get(c) for c in EVENT_COLS)


class CampaignStore(object):
    """Writes campaign_runs and campaign_events through the store writer."""

    def __init__(self, writer):
        # type: (Any) -> None
        """writer: open writer with execute(sql, params), or a factory for a with block."""
        self.writer = writer

    def _exec(self, sql, params):
        # type: (str, tuple) -> None
        if hasattr(self.writer, "execute"):
            self.writer.execute(sql, params)
            return
        with self.writer() as w:
            w.execute(sql, params)

    def ingest(self, records):
        # type: (List[Dict[str, Any]]) -> int
        """Insert every record (duplicates ignored). Returns the number of records offered."""
        sql = "INSERT OR IGNORE INTO campaign_events (%s) VALUES (%s)" % (
            ", ".join(EVENT_COLS), ", ".join("?" * len(EVENT_COLS)))
        for rec in records:
            self._exec(sql, event_row(rec))
        return len(records)

    def close_running_attempts(self, abort_reason):
        # type: (str) -> None
        """46.32: goal attempts left running by a stop become cancelled with abort_reason (attempt_abort form)."""
        from core.execution.attempt_abort import ABORT_REASONS
        if abort_reason not in ABORT_REASONS:
            raise ValueError("abort_reason must be one of %s" % (ABORT_REASONS,))
        import datetime as _dt
        now = _dt.datetime.now(_dt.timezone.utc).isoformat(sep=" ", timespec="seconds")
        self._exec("UPDATE goal_attempt SET status = 'cancelled', abort_reason = ?, "
                   "finished_at = COALESCE(finished_at, ?), updated_at = ? WHERE status = 'running'",
                   (abort_reason, now, now))

    def upsert_run(self, run):
        # type: (Dict[str, Any]) -> None
        """Create the run row once, then update its end time and final state."""
        ins = "INSERT OR IGNORE INTO campaign_runs (%s) VALUES (%s)" % (", ".join(RUN_COLS), ", ".join("?" * len(RUN_COLS)))
        self._exec(ins, tuple(run.get(c) for c in RUN_COLS))
        upd = "UPDATE campaign_runs SET end_wall_ns = ?, final_state = ?, flags_json = ? WHERE campaign_run_id = ?"
        self._exec(upd, (run.get("end_wall_ns"), run.get("final_state"), run.get("flags_json"), run["campaign_run_id"]))


def try_ingest(store, records, log):
    # type: (Optional[CampaignStore], List[Dict[str, Any]], Any) -> bool
    """Ingest, but never let a store failure stop the campaign: the journal keeps the events."""
    if store is None:
        return False
    try:
        store.ingest(records)
        return True
    except Exception as e:
        log("store unavailable (%s); events stay in the journal and are ingested later" % e)
        return False
