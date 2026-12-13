"""
Start gate for campaign plans (spec 46.12): measure the loaded idle, derive the
gate, and wait until the machine is cool enough to start or resume.

heatguard is only the sensor here (api.hottest_now, api.levels). A-LEMS decides
the gate; heatguard's start_cap_c is the loosest gate ever allowed. No
temperature number is hard-coded in this module.

Method: gate_loaded_idle_median_v1 (see research/safety-guard.md).
"""
import logging
import statistics
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

METHOD_ID = "gate_loaded_idle_median_v1"
FRESH_MAX_S = 5.0          # heatguard treats readings older than 5 s as stale
LOG_EVERY_S = 60.0         # one journal line per minute while waiting
WARN_AFTER_S = 1800.0      # spec 3.3: warn after 30 minutes, keep waiting
POLL_S = 5.0               # check often; a 60 s check is too coarse for a hold
CALIBRATE_DEFAULTS = {"settle_s": 300.0, "measure_s": 600.0, "interval_s": 5.0}
GATE_DEFAULTS = {"margin_c": 3.0, "hold_s": 120.0, "resume_hold_s": 60.0}


def read_fresh(api, wall):
    # type: (Any, Callable[[], float]) -> Optional[float]
    """
    One hottest reading, or None when missing or stale.

    Args:
        api: heatguard.api (or a test fake) with hottest_now().
        wall: function returning Unix seconds now.

    Returns:
        The hottest temperature in C, or None. None always means "not cool".
    """
    try:
        r = api.hottest_now()
    except Exception as e:  # sensor read failed: fail closed, never a guessed value
        logger.warning("heatguard hottest_now failed: %s", e)
        return None
    if not isinstance(r, dict) or r.get("hottest_c") is None or r.get("wall") is None:
        return None
    if wall() - float(r["wall"]) > FRESH_MAX_S:
        return None
    return float(r["hottest_c"])


def read_power(api, wall):
    # type: (Any, Callable[[], float]) -> Optional[float]
    """GPU power (W) from heatguard's fresh live view, or None (no view, stale, or no GPU power)."""
    try:
        r = api.live_status()
    except Exception as e:  # a missing reading never becomes a guessed value
        logger.warning("heatguard live_status failed: %s", e)
        return None
    if not isinstance(r, dict) or r.get("gpu_w") is None or r.get("wall") is None:
        return None
    if wall() - float(r["wall"]) > FRESH_MAX_S:
        return None
    return float(r["gpu_w"])


def calibrate(api, clock, settle_s, measure_s, interval_s):
    # type: (Any, Any, float, float, float) -> Dict[str, Any]
    """
    Loaded idle: settle, then the median of fresh readings over measure_s.

    Returns:
        {"ok": True, idle_c, spread_c, n, missing} or {"ok": False, reason}.
        Calibration fails when more readings are missing than present, because a
        reference built from a minority of samples is not trustworthy.
    """
    clock.sleep(settle_s)
    vals, missing = [], 0     # type: List[float], int
    watts = []                # type: List[float]  # loaded-idle GPU power, for heatguard's idle check
    end = clock.monotonic() + measure_s
    while clock.monotonic() < end:
        v = read_fresh(api, clock.wall)
        if v is None:
            missing += 1
        else:
            vals.append(v)
        w = read_power(api, clock.wall)
        if w is not None:
            watts.append(w)
        clock.sleep(interval_s)
    if not vals or missing > len(vals):
        return {"ok": False, "reason": "calibration had %d fresh and %d missing readings" % (len(vals), missing)}
    return {"ok": True, "idle_c": statistics.median(vals), "spread_c": max(vals) - min(vals),
            "n": len(vals), "missing": missing, "method": METHOD_ID,
            "idle_gpu_w": statistics.median(watts) if watts else None, "gpu_w_n": len(watts)}


def gate_value(levels, idle_c, margin_c, manual=None):
    # type: (Optional[Dict[str, Any]], Optional[float], float, Optional[float]) -> Tuple[Optional[float], str]
    """
    The start gate: min(idle + margin, start_cap_c), or min(manual, start_cap_c).

    Returns:
        (gate_c, source) or (None, reason) when it cannot be decided; the caller holds.
    """
    cap = (levels or {}).get("start_cap_c")
    if cap is None:
        return None, "heatguard gave no start_cap_c"
    if manual is not None:
        return min(float(manual), float(cap)), "manual"
    if idle_c is None:
        return None, "no calibrated idle (run a calibrate_gate step first)"
    return min(idle_c + margin_c, float(cap)), "calibrated"


def wait_for(api, clock, limit_c, hold_s, note, max_wait_s=None):
    # type: (Any, Any, float, float, Callable[..., None], Optional[float]) -> Optional[str]
    """
    Wait until the hottest fresh reading stays at or below limit_c for hold_s.

    note(kind, **fields) journals progress: gate_wait every minute, gate_warning once
    after 30 minutes. Never times out unless max_wait_s is set.

    Returns:
        None when the condition held, else the reason to hold for a human.
    """
    start = clock.monotonic()
    held_since, last_log, warned = None, None, False   # type: Optional[float], Optional[float], bool
    while True:
        now = clock.monotonic()
        v = read_fresh(api, clock.wall)
        held_since = (held_since or now) if (v is not None and v <= limit_c) else None
        if held_since is not None and now - held_since >= hold_s:
            note("gate_passed", limit_c=limit_c, hottest_c=v, waited_s=round(now - start))
            return None
        if last_log is None or now - last_log >= LOG_EVERY_S:
            note("gate_wait", limit_c=limit_c, hottest_c=v, waited_s=round(now - start))
            last_log = now
        if not warned and now - start >= WARN_AFTER_S:
            note("gate_warning", limit_c=limit_c, hottest_c=v, waited_s=round(now - start))
            warned = True
        if max_wait_s is not None and now - start >= max_wait_s:
            return "gate %.1f C not reached in %.0f s (last reading %s)" % (limit_c, max_wait_s, v)
        clock.sleep(POLL_S)
