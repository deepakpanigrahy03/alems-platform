"""
Heartbeat files. A heartbeat proves only what it states; each has its own freshness limit.

  progress heartbeat   written by the sequencer: session, attempt, phase, last progress time
  recorder heartbeat   last successful sample write time for each main measurement source
  runner heartbeat     written by the runner for the watchdog: state, step, journal seq, counter

The watchdog judges the runner heartbeat by watching for changes on its own monotonic
clock, so the counter changes on every write even when nothing else does.
"""
import json
import os
from typing import Any, Dict, Optional

PROGRESS_FILE = "progress_heartbeat.json"
RECORDER_FILE = "recorder_heartbeat.json"
RUNNER_FILE = "runner_heartbeat.json"


def atomic_write_json(path, data):
    # type: (str, Dict[str, Any]) -> None
    """Write to a temp file, fsync, rename: readers never see a half-written file."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, sort_keys=True, default=str)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path):
    # type: (str) -> Optional[Dict[str, Any]]
    """The file's object, or None when missing or unreadable (a writer mid-rename)."""
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class RunnerHeartbeat(object):
    """The runner's heartbeat file, read by the watchdog."""

    def __init__(self, path):
        # type: (str) -> None
        self.path, self.counter = path, 0

    def beat(self, state, step_id, journal_seq, pid):
        # type: (str, Optional[str], int, int) -> None
        """Rewrite the heartbeat; the counter always changes."""
        self.counter += 1
        atomic_write_json(self.path, {"state": state, "step_id": step_id, "journal_seq": journal_seq,
                                      "pid": pid, "counter": self.counter})


def progress_reader(folder):
    """Reader for the stall check: the sequencer's progress heartbeat, or None."""
    return lambda: read_json(os.path.join(folder, PROGRESS_FILE))


def recorder_reader(folder):
    """Reader for the stall check: {source: last write wall time} for each main source."""
    def _read():
        data = read_json(os.path.join(folder, RECORDER_FILE)) or {}
        return data.get("sources", {})
    return _read
