"""
Append-only campaign journal (one JSON object per line), flushed to disk for every event.

Order for every critical transition:
  (1) journal the intent, (2) fsync, (3) act, (4) journal the result, (5) ingest into the
  store idempotently, keyed by (campaign_run_id, seq).
The journal is authoritative for steps, retries, server transitions and orchestration
decisions. Watchdog events keep their own identity (watchdog_id, seq) and are linked here
by those ids, never renumbered.
"""
import json
import os
import time
from typing import Any, Dict, Iterator, List, Optional


class Journal(object):
    """One campaign run's journal file."""

    def __init__(self, path, campaign_run_id):
        # type: (str, str) -> None
        """Open (or continue) the journal; seq continues from the last complete line."""
        self.path, self.campaign_run_id = path, campaign_run_id
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        records = self.read_all()
        self.seq = records[-1]["seq"] if records else 0

    def append(self, kind, **fields):
        # type: (str, Any) -> Dict[str, Any]
        """
        Write one event and fsync before returning.

        Returns:
            The record written (with seq, campaign_run_id, mono_ns, wall_ns).
        """
        self.seq += 1
        rec = dict(fields, campaign_run_id=self.campaign_run_id, seq=self.seq, kind=kind,
                   mono_ns=time.monotonic_ns(), wall_ns=time.time_ns())
        line = json.dumps(rec, sort_keys=True, default=str) + "\n"
        with open(self.path, "a") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())   # the action that follows may crash the machine; the intent must be on disk
        return rec

    def read_all(self):
        # type: () -> List[Dict[str, Any]]
        """All complete records. A torn last line (crash mid-write) is skipped, never fatal."""
        if not os.path.exists(self.path):
            return []
        out = []
        with open(self.path) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue   # only a crash mid-write produces this, and only on the last line
        return out

    def of_kind(self, *kinds):
        # type: (str) -> Iterator[Dict[str, Any]]
        """Records of the given kinds, in order."""
        for r in self.read_all():
            if r.get("kind") in kinds:
                yield r


def pending_commands(records):
    # type: (List[Dict[str, Any]]) -> List[Dict[str, Any]]
    """Commands journalled as sent with no recorded outcome (to resolve by asking the watchdog)."""
    done = {r["command_id"] for r in records if r.get("kind") == "command_outcome"}
    return [r for r in records if r.get("kind") == "command_sent" and r["command_id"] not in done]


def last_of(records, kind):
    # type: (List[Dict[str, Any]], str) -> Optional[Dict[str, Any]]
    """The last record of one kind, or None."""
    for r in reversed(records):
        if r.get("kind") == kind:
            return r
    return None
