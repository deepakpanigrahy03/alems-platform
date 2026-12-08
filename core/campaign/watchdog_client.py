"""
Runner side of the runner-watchdog command protocol.

Commands: supervise, stop, resume, reconcile, status. Every command carries command_id
(unique, stable), campaign_run_id, session_id and command_type, and is journalled by the
runner before it is sent. The watchdog acknowledges each command with its own event id and
outcome. A repeated command with the same command_id returns the first outcome and does
nothing again, so a duplicate resume never starts the same attempt twice. After a runner
restart, a command with no recorded outcome is resolved by asking the watchdog for that
command_id before anything is retried.

File protocol (state folder shared with the watchdog; format version PROTOCOL):
  commands/<command_id>.json   written by the runner (atomic rename)
  command_acks.jsonl           appended by the watchdog: one line per first outcome
  watchdog_status.json         written by the watchdog: state, workload, exit code, start conditions
  events.jsonl                 the watchdog's own event journal (authoritative for its decisions)
  runner_heartbeat.json        written by the runner (see heartbeats.py)
"""
import json
import os
import time
import uuid
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, NamedTuple, Optional

from core.campaign.heartbeats import atomic_write_json, read_json

PROTOCOL = 1
COMMAND_TYPES = ("supervise", "stop", "resume", "reconcile", "status")

# Workload states as the runner sees them (the client maps watchdog states onto these).
WORKLOAD_RUNNING = "running"            # the workload runs under supervision
WORKLOAD_EXITED = "exited"              # the workload ended by itself (exit_code set)
WORKLOAD_STOPPED_THERMAL = "stopped_thermal"   # the watchdog stopped it for heat; cooling or waiting
WORKLOAD_STOPPED = "stopped"            # stopped on a runner request and verified idle
WORKLOAD_PAUSED = "paused_alert"        # watchdog in PAUSED_ALERT: operator review needed
WORKLOAD_NONE = "none"                  # nothing supervised


class Ack(NamedTuple):
    """The watchdog's first outcome for one command."""

    command_id: str
    outcome: str            # 'accepted', 'done', 'refused', ...
    watchdog_id: Optional[str]
    watchdog_seq: Optional[int]
    detail: Optional[str]


def new_command_id():
    # type: () -> str
    return uuid.uuid4().hex


class WatchdogClient(ABC):
    """What the runner needs from the watchdog."""

    @abstractmethod
    def send(self, command_type, command_id, campaign_run_id, session_id, args):
        # type: (str, str, str, Optional[str], Dict[str, Any]) -> Optional[Ack]
        """Send one command; return its Ack, or None when no ack arrived in time (outcome uncertain)."""

    @abstractmethod
    def outcome(self, command_id):
        # type: (str) -> Optional[Ack]
        """The recorded outcome of a command, or None if the watchdog never saw it."""

    @abstractmethod
    def status(self):
        # type: () -> Dict[str, Any]
        """Current status: workload (one of the WORKLOAD_* values), exit_code, state, start_conditions_met, hottest_c."""

    @abstractmethod
    def events_since(self, seq):
        # type: (int) -> List[Dict[str, Any]]
        """Watchdog events with seq greater than the given one (for linking, never renumbered)."""

    @abstractmethod
    def beat(self, heartbeat):
        # type: (Dict[str, Any]) -> None
        """Write the runner heartbeat the watchdog watches."""


class FileWatchdogClient(WatchdogClient):
    """The file protocol above, for a watchdog running as a service (systemd user unit or launchd agent)."""

    def __init__(self, state_dir, ack_timeout_s=30.0, sleep=time.sleep):
        # type: (str, float, Callable[[float], None]) -> None
        self.dir, self.ack_timeout_s, self.sleep = state_dir, ack_timeout_s, sleep
        self.heartbeat_counter = 0

    def _p(self, *parts):
        return os.path.join(self.dir, *parts)

    def available(self):
        # type: () -> bool
        """True when a watchdog status file exists (the watchdog service is up)."""
        return os.path.isfile(self._p("watchdog_status.json"))

    def send(self, command_type, command_id, campaign_run_id, session_id, args):
        if command_type not in COMMAND_TYPES:
            raise ValueError("unknown command type %s" % command_type)
        atomic_write_json(self._p("commands", "%s.json" % command_id), {
            "protocol": PROTOCOL, "command_id": command_id, "command_type": command_type,
            "campaign_run_id": campaign_run_id, "session_id": session_id, "args": args, "wall": time.time()})
        deadline = time.monotonic() + self.ack_timeout_s
        while time.monotonic() < deadline:
            ack = self.outcome(command_id)
            if ack is not None:
                return ack
            self.sleep(0.5)
        return None

    def outcome(self, command_id):
        path = self._p("command_acks.jsonl")
        if not os.path.exists(path):
            return None
        with open(path) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("command_id") == command_id:
                    return Ack(command_id, rec.get("outcome"), rec.get("watchdog_id"), rec.get("watchdog_seq"),
                               rec.get("detail"))
        return None

    def status(self):
        return read_json(self._p("watchdog_status.json")) or {"workload": WORKLOAD_NONE, "state": None}

    def events_since(self, seq):
        path, out = self._p("events.jsonl"), []
        if not os.path.exists(path):
            return out
        with open(path) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("seq", 0) > seq:
                    out.append(rec)
        return out

    def beat(self, heartbeat):
        self.heartbeat_counter += 1
        atomic_write_json(self._p("runner_heartbeat.json"), dict(heartbeat, counter=self.heartbeat_counter))
