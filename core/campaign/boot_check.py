"""
core/campaign/boot_check.py: boot time checks for continued campaign runs (46.31).

Author: Deepak Panigrahy

A server check or a gate calibration made before the last boot says nothing about the machine now:
the server is gone and the idle is a different idle. A continued run therefore runs those steps again.
"""

REDO_KINDS = ("server", "calibrate_gate")


def boot_time_s(path="/proc/stat"):
    """Last boot as Unix seconds (btime), or None where the system does not say."""
    try:
        with open(path) as f:
            for ln in f:
                if ln.startswith("btime "):
                    return int(ln.split()[1])
    except (OSError, ValueError):
        return None
    return None


def before_boot(rec, boot_s):
    """True when a journal record (wall_ns) is older than the last boot."""
    w = rec.get("wall_ns")
    return boot_s is not None and w is not None and w / 1e9 < boot_s


def steps_to_redo(records, steps, done, boot_s):
    """Finished server and calibrate_gate steps whose step_done record is from before the last boot."""
    if boot_s is None:
        return []
    finished = {r.get("step_id"): r for r in records if r.get("kind") == "step_done"}
    return [s["step_id"] for s in steps
            if s.get("kind") in REDO_KINDS and s.get("step_id") in done
            and s["step_id"] in finished and before_boot(finished[s["step_id"]], boot_s)]
