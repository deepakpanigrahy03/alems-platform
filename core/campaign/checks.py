"""
The five campaign checks. Checks only read; they never start, stop or signal anything.

Every check declares the platforms and capabilities it needs. A campaign that requests a
check its machine cannot support is refused before the first step, unless the operator
drops the check explicitly (recorded on the campaign run).

Readings come through small reader callables held by CheckContext, so the same check runs
on real machines and in unit tests with fakes.
"""
import platform as _platform
import re
import subprocess
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from core.campaign.verdicts import CheckResult, Phase, Verdict

# Defaults; a campaign file may override them in its 'settings' block.
DEFAULTS = {
    "memory_floor_pct": 30.0,        # before a step: wait while available memory is below this
    "memory_stop_floor_pct": 12.0,   # during a step: stop and resume below this, before the OS kills the child
    "stall_min": 30.0,               # execution stall: no progress heartbeat for this many minutes
    "recorder_stale_s": 60.0,        # a measurement source with no sample write for this long is stale
    "recorder_mode": "give_up",      # 'give_up' (default) or 'record_and_continue' (diagnostic campaigns only)
    "other_users_wait_if_unknown": False,   # GPU processes not enumerable: refuse, unless the profile allows wait
}


def current_platform():
    # type: () -> str
    """'linux' or 'darwin' (lower case), as used in check declarations."""
    return _platform.system().lower()


class CheckContext(object):
    """Everything a check may read. Readers are injected; missing readers mean 'not available'."""

    def __init__(self, platform=None, settings=None, readers=None, expected_model=None, now_wall=None):
        # type: (Optional[str], Optional[Dict[str, Any]], Optional[Dict[str, Callable]], Optional[str], Optional[Callable]) -> None
        """settings: merged DEFAULTS and campaign settings; readers: name -> callable."""
        self.platform = platform or current_platform()
        self.settings = dict(DEFAULTS, **(settings or {}))
        self.readers = dict(readers or {})
        self.expected_model = expected_model
        self.now_wall = now_wall or time.time

    def read(self, name, *args):
        # type: (str, Any) -> Any
        """Call one reader; a missing reader is a programming error, surfaced as a check error."""
        if name not in self.readers:
            raise LookupError("no reader '%s' configured" % name)
        return self.readers[name](*args)


class Check(ABC):
    """Base class: name, supported platforms, required capabilities, evaluate()."""

    name = "check"
    platforms = frozenset({"linux", "darwin"})  # type: FrozenSet[str]
    capabilities = frozenset()  # type: FrozenSet[str]

    def supported(self, platform, machine_caps):
        # type: (str, FrozenSet[str]) -> Tuple[bool, str]
        """(supported, why not) for this machine."""
        if platform not in self.platforms:
            return False, "%s does not run on %s" % (self.name, platform)
        missing = sorted(set(self.capabilities) - set(machine_caps))
        if missing:
            return False, "%s needs capabilities %s on this machine" % (self.name, ", ".join(missing))
        return True, ""

    @abstractmethod
    def evaluate(self, phase, ctx):
        # type: (Phase, CheckContext) -> CheckResult
        """Read, decide, return a CheckResult. Never act."""

    def _r(self, verdict, reason="", raw=None):
        # type: (Verdict, str, Optional[Dict[str, Any]]) -> CheckResult
        return CheckResult(self.name, verdict, reason, raw)


class ThermalStatusCheck(Check):
    """Status only: before a step, wait until the watchdog says start conditions are met."""

    name = "thermal"
    capabilities = frozenset({"watchdog"})

    def evaluate(self, phase, ctx):
        status = ctx.read("watchdog_status") or {}
        raw = {"watchdog_state": status.get("state"), "hottest_c": status.get("hottest_c")}
        if phase == Phase.BEFORE and not status.get("start_conditions_met"):
            return self._r(Verdict.WAIT, "watchdog reports start conditions not met", raw)
        # The watchdog, not this check, stops workloads: during a step this check is always ok.
        return self._r(Verdict.OK, "", raw)


class MemoryCheck(Check):
    """Available memory against per-platform floors; raw platform readings always recorded."""

    name = "memory"

    def evaluate(self, phase, ctx):
        reading = ctx.read("memory")   # dict: available_pct plus raw platform values, or None
        if reading is None or reading.get("available_pct") is None:
            if phase == Phase.BEFORE:
                return self._r(Verdict.WAIT, "memory could not be read", {"reading": reading})
            return self._r(Verdict.GIVE_UP, "memory could not be read during a step", {"reading": reading})
        pct = float(reading["available_pct"])
        if phase == Phase.BEFORE and pct < ctx.settings["memory_floor_pct"]:
            return self._r(Verdict.WAIT, "available memory %.1f%% below floor %.1f%%"
                           % (pct, ctx.settings["memory_floor_pct"]), reading)
        if phase == Phase.DURING and pct < ctx.settings["memory_stop_floor_pct"]:
            return self._r(Verdict.STOP_AND_RESUME, "available memory %.1f%% below stop floor %.1f%%"
                           % (pct, ctx.settings["memory_stop_floor_pct"]), reading)
        return self._r(Verdict.OK, "", reading)


class StallCheck(Check):
    """Execution stall from the progress heartbeat; recorder stall per measurement source."""

    name = "stall"

    def evaluate(self, phase, ctx):
        if phase != Phase.DURING:
            return self._r(Verdict.OK)
        now = ctx.now_wall()
        progress = ctx.read("progress_heartbeat")   # dict with last_progress_wall, or None
        raw = {"progress": progress}
        exec_stale, signal = self._execution_age(ctx, progress, now)
        raw["signal"] = signal
        if exec_stale is not None and exec_stale > ctx.settings["stall_min"] * 60:
            return self._r(Verdict.STOP_AND_RESUME, "no progress for %.0f min (%s)" % (exec_stale / 60, signal), raw)
        return self._recorder(ctx, now, raw)

    def _execution_age(self, ctx, progress, now):
        # type: (CheckContext, Optional[Dict[str, Any]], float) -> Tuple[Optional[float], str]
        """Seconds since progress; the heartbeat is primary, log growth only a fallback."""
        if progress and progress.get("last_progress_wall") is not None:
            return now - float(progress["last_progress_wall"]), "progress_heartbeat"
        if "log_last_growth_wall" in ctx.readers:
            last = ctx.read("log_last_growth_wall")
            return (now - float(last), "log_growth_secondary") if last is not None else (None, "none")
        return None, "none"

    def _recorder(self, ctx, now, raw):
        # type: (CheckContext, float, Dict[str, Any]) -> CheckResult
        """Each main source is judged on its own: one healthy source proves nothing about the others."""
        if "recorder_heartbeat" not in ctx.readers:
            return self._r(Verdict.OK, "", raw)
        sources = ctx.read("recorder_heartbeat") or {}
        stale = sorted(s for s, t in sources.items()
                       if t is None or now - float(t) > ctx.settings["recorder_stale_s"])
        raw["recorder_sources"], raw["recorder_stale"] = sources, stale
        if not stale:
            return self._r(Verdict.OK, "", raw)
        if ctx.settings["recorder_mode"] == "record_and_continue":
            raw["measurement_degraded"] = True   # the runner flags the campaign and attempt and records the gap
            return self._r(Verdict.OK, "recorder stale for %s (record-and-continue mode)" % ", ".join(stale), raw)
        return self._r(Verdict.GIVE_UP, "recorder stall: no samples from %s" % ", ".join(stale), raw)


class ModelServerCheck(Check):
    """Read-only server health: the expected model must answer. Never starts or stops the server."""

    name = "model_server"

    def evaluate(self, phase, ctx):
        if phase == Phase.AFTER:
            return self._r(Verdict.OK)
        answers, raw = ctx.read("server_answers", ctx.expected_model)
        if answers:
            return self._r(Verdict.OK, "", raw)
        if phase == Phase.BEFORE:
            return self._r(Verdict.WAIT, "expected model %s does not answer" % ctx.expected_model, raw)
        return self._r(Verdict.STOP_AND_RESUME, "model server stopped answering", raw)


class OtherUsersCheck(Check):
    """Another user's GPU work. Covers GPU contention only, not CPU or memory."""

    name = "other_users"
    capabilities = frozenset({"gpu_process_list"})

    def evaluate(self, phase, ctx):
        enumerable, foreign = ctx.read("gpu_processes")   # (bool, list of {pid, user, name})
        raw = {"enumerable": enumerable, "foreign": foreign, "covers": "GPU contention only"}
        if phase != Phase.BEFORE:
            return self._r(Verdict.OK, "", raw)
        if not enumerable:
            if ctx.settings["other_users_wait_if_unknown"]:
                return self._r(Verdict.WAIT, "GPU processes cannot be enumerated (profile allows wait)", raw)
            return self._r(Verdict.GIVE_UP, "GPU processes cannot be enumerated; never assume the GPU is idle", raw)
        if foreign:
            return self._r(Verdict.WAIT, "another user's GPU work is running (%d processes)" % len(foreign), raw)
        return self._r(Verdict.OK, "", raw)


CHECKS = {c.name: c for c in (ThermalStatusCheck, MemoryCheck, StallCheck, ModelServerCheck, OtherUsersCheck)}


def build_checks(names, platform, machine_caps, dropped=()):
    # type: (List[str], str, FrozenSet[str], Tuple[str, ...]) -> Tuple[List[Check], List[str]]
    """
    Instantiate requested checks and find the ones this machine cannot support.

    Returns:
        (checks to run, refusal reasons). A non-empty refusal list means the campaign is refused.
    """
    checks, refusals = [], []  # type: List[Check], List[str]
    for name in names:
        if name in dropped:
            continue
        if name not in CHECKS:
            refusals.append("unknown check '%s'" % name)
            continue
        c = CHECKS[name]()
        ok, why = c.supported(platform, machine_caps)
        if ok:
            checks.append(c)
        else:
            refusals.append(why)
    return checks, refusals


def read_memory():
    # type: () -> Optional[Dict[str, Any]]
    """Linux: MemAvailable and MemTotal; macOS: memory_pressure level and free percentage. Raw values kept."""
    try:
        if current_platform() == "darwin":
            return _read_memory_macos()
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0])   # kB
        return {"available_pct": round(100.0 * info["MemAvailable"] / info["MemTotal"], 2),
                "mem_available_kb": info["MemAvailable"], "mem_total_kb": info["MemTotal"]}
    except Exception as e:
        return {"available_pct": None, "error": str(e)}


def _read_memory_macos():
    # type: () -> Dict[str, Any]
    """Parse `memory_pressure` output (free percentage and the system-wide level when printed)."""
    out = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=8).stdout
    free = re.search(r"free percentage:\s*(\d+)%", out)
    level = re.search(r"memory pressure level[^:]*:\s*(\w+)", out, re.I)
    return {"available_pct": float(free.group(1)) if free else None,
            "pressure_level": level.group(1) if level else None}
