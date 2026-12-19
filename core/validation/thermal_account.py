"""
core/validation/thermal_account.py: the HeatSpan adapter of the thermal subject (SPEC 46.19 v2 with the HeatSpan delta).

A-LEMS holds no thermal accounting math. This module only reads the store (read only), builds a heatspan Trace from
te_thermal_samples (hottest valid zone per grid cell, heatspan.from_zones) and heatspan Windows from goal_attempt and
the session's spans (goal, attempt, pause, idle, workload), calls heatspan.account and returns the Account as it is.
Times are seconds since the thermal session's start_ns, for the trace and the windows alike (origin "none").
Baseline: the loaded idle temperature stored for the session; when the store has none, exposure is reported missing
by HeatSpan (never defaulted). Calls and tools (call view) need the span mapping and are not windows yet.
"""
import csv
import os
from dataclasses import replace

try:
    import heatspan
except ImportError:            # optional: the trust laws work without it
    heatspan = None
MISSING = "HeatSpan not installed in this venv: pip install -r requirements.txt"

VIEWS = {   # window kinds that own time in each view; goals stay the success units
    "goal": ("goal", "pause", "guard_rest", "idle", "workload", "other"),
    "attempt": ("attempt", "pause", "guard_rest", "idle", "workload", "other"),
}
TEMP_UNITS = ("C", "c", "degC", "celsius", "Celsius")


def session_of_run(conn, run_id):
    """Thermal session whose workload window holds the run's t0, or None."""
    r = conn.execute("SELECT s.session_id FROM te_session s WHERE (SELECT min(mark_wall_ns) FROM run_boundary_reads "
                     "WHERE run_id = ? AND mark = 't0') BETWEEN s.workload_start_ns AND s.workload_end_ns", (run_id,)).fetchone()
    return r[0] if r else None


def session_of_goal(conn, goal_id):
    r = conn.execute("SELECT run_id FROM goal_attempt WHERE goal_id = ? AND run_id IS NOT NULL ORDER BY attempt_number "
                     "LIMIT 1", (goal_id,)).fetchone()
    return session_of_run(conn, r[0]) if r else None


def baseline_c(conn, session_id):
    """(loaded idle temperature in C, source) of the session, or (None, reason)."""
    marks = ",".join("?" * len(TEMP_UNITS))
    r = conn.execute("SELECT max(median_value), group_concat(DISTINCT method_id) FROM te_idle_window WHERE session_id = ? "
                     "AND unit IN (%s)" % marks, (session_id,) + TEMP_UNITS).fetchone()
    if r and r[0] is not None:
        return float(r[0]), "te_idle_window (hottest zone median, %s)" % r[1]
    return None, "no loaded idle temperature stored for this session (te_idle_window has no temperature channel)"


def _session(conn, session_id):
    r = conn.execute("SELECT start_ns, end_ns, workload_start_ns, workload_end_ns FROM te_session WHERE session_id = ?",
                     (session_id,)).fetchone()
    if not r or r[0] is None or r[1] is None:
        raise ValueError("thermal session %s has no start or end (open session?)" % session_id)
    return r


def samples(conn, session_id):
    """[(timestamp_ns, temp_celsius, zone_id, valid)] of the session."""
    return conn.execute("SELECT timestamp_ns, temp_celsius, zone_id, coalesce(quality_flag, 'VALID') = 'VALID' "
                        "FROM te_thermal_samples WHERE session_id = ? ORDER BY timestamp_ns", (session_id,)).fetchall()


def _success(rows, has_vc):
    """Goal verdict from its attempts: verified_correct when stored, else outcome; None when unscored."""
    if has_vc and any(r["vc"] is not None for r in rows):
        return any(r["vc"] == 1 for r in rows)
    outs = [str(r["outcome"] or "").lower() for r in rows]
    if any(o == "success" for o in outs) or any(r["win"] == 1 for r in rows):
        return True
    if outs and all(o in ("failure", "fail") for o in outs):
        return False
    return None


def windows(conn, session_id, run_ids):
    """(heatspan Windows, notes) of the session in seconds since its start_ns."""
    s0, s1, ws, we = _session(conn, session_id)
    sec = lambda ns: (ns - s0) / 1e9
    notes = []
    cols = [r[1] for r in conn.execute("PRAGMA table_info(goal_attempt)")]
    has_vc = "verified_correct" in cols
    q = ("SELECT goal_id, attempt_id, run_id, attempt_number, is_winning, outcome, started_at_ns, finished_at_ns%s "
         "FROM goal_attempt WHERE run_id IN (%s) ORDER BY started_at_ns" % (", verified_correct" if has_vc else "",
                                                                             ",".join("?" * len(run_ids))))
    goals = {}
    out = []
    for r in conn.execute(q, run_ids).fetchall() if run_ids else []:
        if r[6] is None or r[7] is None:
            notes.append("attempt %s has no start or end time; left out" % r[1])
            continue
        a = {"gid": r[0], "aid": r[1], "run": r[2], "win": r[4], "outcome": r[5], "a": r[6], "b": r[7],
             "vc": r[8] if has_vc else None}
        goals.setdefault(r[0], []).append(a)
    if not has_vc:
        notes.append("goal_attempt has no verified_correct in this store; goal success taken from outcome")
    spans = []
    for gid, rows in goals.items():
        ok = _success(rows, has_vc)
        a, b = min(x["a"] for x in rows), max(x["b"] for x in rows)
        out.append(heatspan.Window("goal:%s" % gid, sec(a), sec(b), "goal", ok))
        spans.append((a, b))
        for x in rows:
            out.append(heatspan.Window("attempt:%s" % x["aid"], sec(x["a"]), sec(x["b"]), "attempt",
                                       None if x["outcome"] is None else str(x["outcome"]).lower() == "success",
                                       "goal:%s" % gid, attrs={"run_id": x["run"]}))
    spans.sort()
    for (a0, b0), (a1, _) in zip(spans, spans[1:]):
        if a1 > b0:
            out.append(heatspan.Window("pause:%d" % len([w for w in out if w.kind == "pause"]), sec(b0), sec(a1), "pause"))
    if ws is not None and we is not None:
        out.append(heatspan.Window("workload", sec(ws), sec(we), "workload"))
        if ws > s0:
            out.append(heatspan.Window("idle:pre", 0.0, sec(ws), "idle"))
        if s1 > we:
            out.append(heatspan.Window("idle:post", sec(we), sec(s1), "idle"))
    notes.append("guard rest windows: not in this store; call and tool windows: span mapping pending")
    return out, notes


def account(conn, session_id, run_ids, view="goal"):
    """(heatspan Account, info) of one thermal session; info has baseline, its source, notes and the inputs."""
    if heatspan is None:
        raise RuntimeError(MISSING)
    s0, s1, _, _ = _session(conn, session_id)
    base, source = baseline_c(conn, session_id)
    params = replace(heatspan.DEFAULT, baseline_c=base)
    rows = samples(conn, session_id)
    t = [(r[0] - s0) / 1e9 for r in rows]
    zones = sorted({r[2] for r in rows})
    trace = heatspan.from_zones(t, [r[1] for r in rows], [r[2] for r in rows], params,
                                valid=[bool(r[3]) for r in rows], origin="none", expected_zones=zones)
    ws, notes = windows(conn, session_id, run_ids)
    acc = heatspan.account(trace, ws, session=(0.0, (s1 - s0) / 1e9), view=VIEWS[view])
    info = {"baseline_c": base, "baseline_source": source, "notes": notes, "view": view, "zones": zones,
            "samples": rows, "windows": ws, "start_ns": s0, "end_ns": s1, "heatspan": heatspan.__version__}
    return acc, info


def export(info, folder):
    """temps.csv and windows.csv in HeatSpan's plain input form, for `heatspan report` parity; returns the command."""
    os.makedirs(folder, exist_ok=True)
    s0 = info["start_ns"]
    with open(os.path.join(folder, "temps.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_s", "temp_c", "zone", "valid"])
        for ns, y, z, ok in info["samples"]:
            w.writerow(["%.9f" % ((ns - s0) / 1e9), y, z, 1 if ok else 0])
    with open(os.path.join(folder, "windows.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "start_s", "end_s", "kind", "success", "parent_id"])
        for x in info["windows"]:
            w.writerow([x.id, "%.9f" % x.start, "%.9f" % x.end, x.kind, "" if x.success is None else int(x.success),
                        x.parent or ""])
    cmd = "heatspan report --temps %s/temps.csv --windows %s/windows.csv --session-start 0 --session-end %.9f" % (
        folder, folder, (info["end_ns"] - s0) / 1e9)
    if info["baseline_c"] is not None:
        cmd += " --baseline-c %r" % info["baseline_c"]
    return cmd


def _slug(text):
    import re
    return re.sub("_+", "_", "".join(c if c.isalnum() else "_" for c in text.lower())).strip("_")[:28].rstrip("_")


def law_results(conn, tl, sessions, cache=None):
    """HeatSpan's laws A1 to A9 per thermal session, as cmd_validate law rows: [(law, rows, error)].

    sessions: {session_id: [run ids]}. One row per session (key = session id); the law id is HeatSpan's law name."""
    status = {"holds": tl.HOLD, "fails": tl.FAIL, "not_applicable": tl.UNCHECKED, "unevaluable": tl.UNCHECKED}
    laws, order, errors = {}, [], []
    for sid, runs in sorted(sessions.items()):
        try:
            acc = (cache or {}).get(sid) or account(conn, sid, runs)[0]
        except (ValueError, RuntimeError, sqlite3_error()) as e:
            errors.append("session %s: %s" % (sid, e))
            continue
        for v in acc.laws:
            if v.id not in laws:
                order.append(v.id)
                laws[v.id] = ({"id": _slug(v.name), "spec_id": v.id, "group": "accounting (HeatSpan %s)" % getattr(heatspan, "__version__", "?"),
                               "rule": v.name, "name": v.name, "scope": "session", "op": "=", "tolerance": 0, "unit": ""}, [])
            d = None if v.left is None or v.right is None else float(v.left) - float(v.right)
            laws[v.id][1].append((sid, v.left, v.right, status.get(v.status, tl.UNCHECKED), d if v.status == "fails" else 0.0))
    return [(laws[i][0], laws[i][1], None) for i in order], errors


def sqlite3_error():
    import sqlite3
    return sqlite3.Error
