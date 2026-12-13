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


# ---------------------------------------------------------------------------
# HeatguardClient: every plan runs under `heatguard run` (spec 46.12).
# heatguard is the circuit breaker; A-LEMS still runs and measures the goals.
# No temperature numbers live here: heatguard owns the levels per machine.
# ---------------------------------------------------------------------------
import logging
import shutil
import signal
import subprocess

_hg_log = logging.getLogger(__name__)

# heatguard exit codes (heatguard >= 0.4.0.dev10, docs/INTERFACE.md)
HG_DONE = 0
HG_HEAT_STOP = 77          # heat stop, machine confirmed idle: cool, gate, resume
HG_SENSOR_LOSS = 78        # no trustworthy temperature: never restart automatically
HG_IDLE_UNCONFIRMED = 79   # heat stop, workload may still be active: human review
HG_MEMORY_LOW = 80         # free memory under heatguard's floor: human review
HG_HARD_CEILING = 81       # hard ceiling crossed: human review before anything else
SEQ_NOTHING_RAN = 4        # alems sequence: no treatment step completed
TAIL_LINES = 50            # output lines kept with every stop record
STOP_GRACE_S = 60.0        # how long a runner stop waits before killing the group

# Exit codes that must never auto restart, with the plain reason journalled.
HOLD_CODES = {
    HG_SENSOR_LOSS: "sensor loss (heatguard 78): no trustworthy temperature",
    HG_IDLE_UNCONFIRMED: "heat stop but idle not confirmed (heatguard 79): workload may still run",
    HG_MEMORY_LOW: "memory low (heatguard 80)",
    HG_HARD_CEILING: "hard ceiling reached (heatguard 81)",
    SEQ_NOTHING_RAN: "nothing ran (alems sequence exit 4): restarting would fail the same way",
}


def tail_lines(path, n=TAIL_LINES):
    # type: (Optional[str], int) -> List[str]
    """Last n lines of a text file; [] when unreadable (logged by the caller)."""
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, errors="replace") as f:
            return f.read().splitlines()[-n:]
    except OSError as e:
        _hg_log.warning("cannot read workload output %s: %s", path, e)
        return []


class HeatguardClient(WatchdogClient):
    """
    Runs each workload as `heatguard run ... -- <command>` and maps heatguard's
    exit codes onto the runner's workload states. guard_off=True runs the command
    bare (tests only; the CLI refuses it on machines that require a guard).
    """

    def __init__(self, heatguard_bin="heatguard", guard_off=False, popen=subprocess.Popen):
        self.bin, self.guard_off, self._popen = heatguard_bin, guard_off, popen
        self.log_dir = None          # type: Optional[str]  # set by the CLI once the run folder exists
        self.proc = None             # type: Any
        self.starts = 0
        self.last_stop = "first start"
        self._acks = {}              # type: Dict[str, Ack]

    def available(self):
        # type: () -> bool
        """True when the guard can run: heatguard on PATH, or guard_off."""
        return self.guard_off or shutil.which(self.bin) is not None

    def wrap(self, command):
        # type: (List[str]) -> List[str]
        """The full command line. Only behaviour switches, never temperature levels."""
        if self.guard_off:
            return list(command)
        sets = ["--set", "after_heat_stop=return", "--set", "start_gate=false"]
        for k, v in sorted((getattr(self, "overrides", None) or {}).items()):
            sets += ["--set", "%s=%s" % (k, v)]   # acceptance tests only; journalled by the CLI
        if getattr(self, "idle_power_w", None) is not None:   # measured by calibrate_gate on this machine
            sets += ["--set", "idle_power_w=%.2f" % self.idle_power_w]
        return [self.bin, "run"] + sets + ["--"] + list(command)

    def _log_path(self):
        # type: () -> Optional[str]
        return os.path.join(self.log_dir, "workload_output.log") if self.log_dir else None

    def _open_log(self):
        # type: () -> Any
        """Append (never overwrite) and write one header per start or restart."""
        path = self._log_path()
        if not path:
            return subprocess.DEVNULL
        os.makedirs(self.log_dir, exist_ok=True)
        f = open(path, "a")
        f.write("=== start %d at %s; previous stop: %s ===\n"
                % (self.starts, time.strftime("%Y-%m-%dT%H:%M:%S"), self.last_stop))
        f.flush()
        return f

    def send(self, command_type, command_id, campaign_run_id, session_id, args):
        # type: (str, str, str, Optional[int], Dict[str, Any]) -> Optional[Ack]
        """Start, stop or acknowledge. resume is a no-op here: the runner then sends supervise
        with `alems sequence --resume`, so the restart is one code path."""
        if command_type == "supervise":
            ack = self._start(command_id, args)
        elif command_type == "stop":
            ack = self._stop_group(command_id)
        else:
            ack = Ack(command_id, "done", "heatguard", None, None)
        self._acks[command_id] = ack
        return ack

    def _start(self, command_id, args):
        # type: (str, Dict[str, Any]) -> Ack
        if self.proc is not None and self.proc.poll() is None:
            return Ack(command_id, "refused", "heatguard", None, "a workload is already running")
        if self._orphan_alive():
            # a child from an earlier runner is still running: supervise it, never start a second
            return Ack(command_id, "accepted", "heatguard", self.starts, "attached to running pid %s" % self._orphan_pid())
        self.starts += 1
        env = dict(os.environ, **(args.get("env") or {}))   # carries the machine lock token
        out = self._open_log()
        # start_new_session: a stop signal reaches heatguard and every child it started
        self.proc = self._popen(self.wrap(args["command"]), env=env, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        self._write_pid()
        return Ack(command_id, "accepted", "heatguard", self.starts, " ".join(self.wrap(args["command"])))

    def _stop_group(self, command_id):
        # type: (str) -> Ack
        """Runner requested stop: SIGTERM the group, then SIGKILL after the grace period."""
        if self.proc is None or self.proc.poll() is not None:
            return Ack(command_id, "done", "heatguard", None, "nothing running")
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
            self.proc.wait(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            _hg_log.warning("workload ignored SIGTERM for %.0f s; killing its process group", STOP_GRACE_S)
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        except OSError as e:
            return Ack(command_id, "refused", "heatguard", None, "stop failed: %s" % e)
        self.last_stop = "runner stop"
        return Ack(command_id, "done", "heatguard", None, "stopped")

    def outcome(self, command_id):
        # type: (str) -> Optional[Ack]
        return self._acks.get(command_id)

    def status(self):
        # type: () -> Dict[str, Any]
        """Workload state from the process exit code (heatguard's final word on why)."""
        base = {"state": "heatguard", "start_conditions_met": True, "hottest_c": _hottest()}
        if self.proc is None:
            if self._orphan_alive():
                return dict(base, workload=WORKLOAD_RUNNING, reason="attached to pid %s" % self._orphan_pid())
            if self._orphan_pid() is not None:
                self._clear_pid()   # it ended while no runner watched: completion comes from the session state
                return dict(base, workload=WORKLOAD_EXITED, exit_code=None, reason="earlier child ended unwatched")
            return dict(base, workload=WORKLOAD_NONE)
        code = self.proc.poll()
        if code is None:
            return dict(base, workload=WORKLOAD_RUNNING)
        return dict(base, **self._classify(code))

    def _classify(self, code):
        # type: (int) -> Dict[str, Any]
        tail = "\n".join(tail_lines(self._log_path()))
        if code == HG_HEAT_STOP:
            self.last_stop = "heat stop (77)"
            return {"workload": WORKLOAD_STOPPED_THERMAL, "exit_code": code,
                    "reason": "heat stop (heatguard 77)\n" + tail}
        if code in HOLD_CODES:
            self.last_stop = HOLD_CODES[code]
            return {"workload": WORKLOAD_PAUSED, "exit_code": code, "reason": HOLD_CODES[code] + "\n" + tail}
        self.last_stop = "exit %s" % code
        return {"workload": WORKLOAD_EXITED, "exit_code": code, "reason": "exit %s\n%s" % (code, tail)}

    def events_since(self, seq):
        # type: (int) -> List[Dict[str, Any]]
        return []    # heatguard keeps its own event log and report_*.txt

    def beat(self, heartbeat):
        # type: (Dict[str, Any]) -> None
        return None  # no separate watchdog process to tell


def _hottest():
    # type: () -> Optional[float]
    """Hottest reading from heatguard, None when unavailable (never a made-up number)."""
    try:
        from heatguard import api
        r = api.hottest_now()
        return r.get("hottest_c") if isinstance(r, dict) else r
    except Exception as e:  # heatguard not importable or no sensor: status shows NULL
        _hg_log.debug("heatguard hottest_now unavailable: %s", e)
        return None


# --- child pid file: lets a restarted runner find a child that outlived its runner ---
def _pid_path(self):
    # type: () -> Optional[str]
    return os.path.join(self.log_dir, "child.pid") if self.log_dir else None


def _write_pid(self):
    # type: () -> None
    """Record pid and start time; the start time guards against a reused pid."""
    path = self._pid_path()
    if not path or self.proc is None:
        return
    try:
        import psutil
        created = psutil.Process(self.proc.pid).create_time()
    except Exception as e:  # pid file still written; start time NULL means pid-only check
        _hg_log.warning("child start time unavailable: %s", e)
        created = None
    atomic_write_json(path, {"pid": self.proc.pid, "create_time": created})


def _orphan_pid(self):
    # type: () -> Optional[int]
    rec = read_json(self._pid_path()) if self._pid_path() and os.path.exists(self._pid_path()) else None
    return (rec or {}).get("pid")


def _orphan_alive(self):
    # type: () -> bool
    """True when the recorded child is still the same running process."""
    if self.proc is not None:
        return False
    path = self._pid_path()
    rec = read_json(path) if path and os.path.exists(path) else None
    if not rec or not rec.get("pid"):
        return False
    try:
        import psutil
        p = psutil.Process(rec["pid"])
        same = rec.get("create_time") is None or abs(p.create_time() - rec["create_time"]) < 1.0
        return same and p.is_running() and p.status() != psutil.STATUS_ZOMBIE
    except Exception:  # no such process (or psutil missing): not alive
        return False


def _clear_pid(self):
    # type: () -> None
    path = self._pid_path()
    if path and os.path.exists(path):
        os.remove(path)


HeatguardClient._pid_path = _pid_path
HeatguardClient._write_pid = _write_pid
HeatguardClient._orphan_pid = _orphan_pid
HeatguardClient._orphan_alive = _orphan_alive
HeatguardClient._clear_pid = _clear_pid
