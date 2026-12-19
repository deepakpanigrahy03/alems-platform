"""
core/validation/heatguard_files.py: reader of heatguard's output files (contract docs/INTERFACE.md, format 1).

A-LEMS never imports heatguard for the thermal subject: it reads the files heatguard writes, read only, from a folder
given with --heatguard. Only lines and files with "format": 1 are read; any other format is skipped with the reason,
and unknown keys are ignored. Runs are matched by wall time: a run belongs to the watchdog (or recording) whose first
and last event wall_ns hold the run's t0. Levels in force (stop_c, start_level_c, floor, clock_throttle_mhz) come from
that watchdog's summary; a run cut by a crash has no summary, so its levels stay the profile fallback.
"""
import glob
import json
import os

FORMAT = 1
MARK_KINDS = ("stop_rule", "rate_rule", "prochot_stop", "component_limit", "start_rule_met", "resume_rule_met",
              "workload_stopped", "forced_kill", "monitoring_lost", "monitoring_restored", "component_hot",
              "clock_throttled", "clock_recovered")
LEVEL_KEYS = ("stop_c", "start_level_c", "floor", "clock_throttle_mhz", "clock_check_util_pct")
LAW_LEVEL = {"peak_below_stop": "stop_c", "start_temperature": "start_level_c"}


def read(folder):
    """{read, reason, skipped, watchdogs {id: {first, last, version, levels}}, marks [(wall_ns, kind, id, sensor, value)]}."""
    out = {"read": False, "reason": "", "skipped": [], "watchdogs": {}, "marks": []}
    if not folder or not os.path.isdir(folder):
        out["reason"] = "not a folder: %s" % folder
        return out
    for path in glob.glob(os.path.join(folder, "events.jsonl")) + glob.glob(os.path.join(folder, "record", "events.jsonl")):
        with open(path) as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("format") != FORMAT:
                    out["skipped"].append("%s: event format %r" % (os.path.basename(path), e.get("format")))
                    continue
                wid, ns = e.get("watchdog_id"), e.get("wall_ns")
                if wid is None or ns is None:
                    continue
                w = out["watchdogs"].setdefault(wid, {"first": ns, "last": ns, "version": None, "levels": {},
                                                      "session": e.get("session_id")})
                w["first"], w["last"] = min(w["first"], ns), max(w["last"], ns)
                w["version"] = w["version"] or e.get("heatguard_version")
                if e.get("kind") in MARK_KINDS:
                    out["marks"].append((ns, e["kind"], wid, e.get("sensor"), e.get("value_c")))
    for path in glob.glob(os.path.join(folder, "summary_*.json")) + glob.glob(os.path.join(folder, "record", "summary_*.json")):
        try:
            s = json.load(open(path))
        except ValueError:
            out["skipped"].append("%s: not JSON" % os.path.basename(path))
            continue
        if s.get("format") != FORMAT:
            out["skipped"].append("%s: format %r" % (os.path.basename(path), s.get("format")))
            continue
        wid = os.path.splitext(os.path.basename(path))[0].rsplit("_", 1)[-1]
        w = out["watchdogs"].get(wid)
        if w is not None:
            w["levels"] = {k: s[k] for k in LEVEL_KEYS if s.get(k) is not None}
            w["version"] = w["version"] or s.get("heatguard_version")
    out["skipped"] = sorted(set(out["skipped"]))[:5]
    out["marks"].sort()
    out["read"] = bool(out["watchdogs"])
    if not out["read"]:
        out["reason"] = "no format %d events in %s" % (FORMAT, folder)
    return out


def watchdog_at(hg, wall_ns):
    """(watchdog id, its record) whose events span wall_ns, or (None, None)."""
    for wid, w in hg["watchdogs"].items():
        if w["first"] <= wall_ns <= w["last"]:
            return wid, w
    return None, None


def marks_between(hg, a_ns, b_ns):
    return [m for m in hg["marks"] if a_ns <= m[0] <= b_ns]


def override(results, hg, t0_by_run, hold, fail):
    """Judge peak_below_stop and start_temperature against each run's own heatguard level; returns {run: source}."""
    used = {}
    for i, (law, rows, err) in enumerate(results):
        key = LAW_LEVEL.get(law["id"])
        if key is None or not rows:
            continue
        new = []
        for k, l, r, st, d in rows:
            wid, w = watchdog_at(hg, t0_by_run.get(k) or 0)
            lv = (w or {}).get("levels", {}).get(key)
            if lv is not None and l is not None:
                r, d = float(lv), float(l) - float(lv)
                st = hold if d <= law.get("tolerance", 0) else fail
                used[k] = "heatguard %s (%s)" % (wid, w.get("version") or "version unknown")
            new.append((k, l, r, st, d))
        results[i] = (law, new, err)
    return used
