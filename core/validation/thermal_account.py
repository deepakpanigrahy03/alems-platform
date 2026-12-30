"""
core/validation/thermal_account.py: the HeatSpan adapter of the thermal subject (SPEC 46.19 v2 with the HeatSpan delta).

A-LEMS holds no thermal accounting math. This module only reads the store (read only), builds a heatspan Trace from
te_thermal_samples (hottest valid zone per grid cell, heatspan.from_zones) and heatspan Windows from goal_attempt and
the session's spans (goal, attempt, pause, idle, workload), calls heatspan.account and returns the Account as it is.
Times are seconds since the thermal session's start_ns rounded down to a whole UTC second, for the trace and the
windows alike (origin "none"), so HeatSpan's 1 s cells are whole UTC seconds [n, n+1) (46.19 B31).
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
    if r:
        return r[0]
    # aborted sessions have no stored workload window: the latest aborted session started before t0 that bounds it (B26)
    t0 = conn.execute("SELECT min(mark_wall_ns) FROM run_boundary_reads WHERE run_id = ? AND mark = 't0'", (run_id,)).fetchone()[0]
    if t0 is None:
        return None
    a = conn.execute("SELECT session_id FROM te_session WHERE end_ns IS NULL AND start_ns <= ? ORDER BY start_ns DESC LIMIT 1",
                     (t0,)).fetchone()
    if not a:
        return None
    try:
        b = session_bounds(conn, a[0])
    except ValueError:
        return None
    return a[0] if b[2] is not None and b[2] <= t0 <= b[1] else None


def session_of_goal(conn, goal_id):
    view = "v_goal_attempt" if _has_table(conn, "v_goal_attempt") else "goal_attempt"   # stores before v152
    r = conn.execute("SELECT run_id FROM %s WHERE goal_id = ? AND run_id IS NOT NULL ORDER BY attempt_number "
                     "LIMIT 1" % view, (goal_id,)).fetchone()
    return session_of_run(conn, r[0]) if r else None


def baseline_c(conn, session_id):
    """(loaded idle temperature in C, source) of the session, or (None, reason)."""
    marks = ",".join("?" * len(TEMP_UNITS))
    r = conn.execute("SELECT max(median_value), group_concat(DISTINCT method_id) FROM te_idle_window WHERE session_id = ? "
                     "AND unit IN (%s)" % marks, (session_id,) + TEMP_UNITS).fetchone()
    if r and r[0] is not None:
        return float(r[0]), "te_idle_window (hottest zone median, %s)" % r[1]
    return None, "no loaded idle temperature stored for this session (te_idle_window has no temperature channel)"


def session_bounds(conn, session_id):
    """(start_ns, end_ns, workload_start_ns, workload_end_ns, bounded) of a thermal session.

    A closed session returns its stored values. An aborted session (no end, no workload window) is bounded by its own
    recording: end = the earlier of the next session's start and its last recorded sample; workload = its first run
    start (t0 inside that span) to the end. Nothing is written; bounded is True for such a session (B26)."""
    r = conn.execute("SELECT start_ns, end_ns, workload_start_ns, workload_end_ns FROM te_session WHERE session_id = ?",
                     (session_id,)).fetchone()
    if not r or r[0] is None:
        raise ValueError("thermal session %s has no start" % session_id)
    if r[1] is not None:
        return tuple(r) + (False,)
    s0 = r[0]
    nxt = conn.execute("SELECT min(start_ns) FROM te_session WHERE start_ns > ?", (s0,)).fetchone()[0]
    last = None
    for tab in ("te_thermal_samples", "te_sensor_samples"):
        if _has_table(conn, tab):
            x = conn.execute("SELECT max(timestamp_ns) FROM %s WHERE session_id = ?" % tab, (session_id,)).fetchone()[0]
            last = x if last is None or (x is not None and x > last) else last
    ends = [x for x in (nxt, last) if x is not None]
    if not ends:
        raise ValueError("thermal session %s is aborted and has no recorded sample to bound it" % session_id)
    s1 = min(ends)
    w0 = conn.execute("SELECT min(mark_wall_ns) FROM run_boundary_reads WHERE mark = 't0' AND mark_wall_ns BETWEEN ? AND ?",
                      (s0, s1)).fetchone()[0] if _has_table(conn, "run_boundary_reads") else None
    return (s0, s1, w0 if w0 is not None else r[2], s1 if w0 is not None else r[3], True)


NS_PER_S = 1_000_000_000   # unit conversion only


def _session(conn, session_id):
    """
    (s0, s1, w0, w1) of one thermal session, with s0 rounded down to a whole UTC second.

    s0 is the origin of every relative time in this module (trace, windows, run spans, export). heatspan.from_zones
    starts its grid at the floor of the first time it receives, so a start with a fraction of a second shifted every
    cell by that fraction; on a whole second the cells are [n, n+1) in UTC, independent of when recording started.
    """
    s0, s1, w0, w1 = session_bounds(conn, session_id)[:4]
    return (s0 // NS_PER_S) * NS_PER_S, s1, w0, w1


DIE_SENSORS_SQL = (
    # die probes named by the recorder's own sensor catalog (kind sensor, scope die, or package on AMD k10temp)
    "SELECT DISTINCT json_extract(e.value, '$.id') FROM te_sensor_catalog c, json_each(c.catalog_json) e "
    "WHERE json_extract(e.value, '$.kind') = 'sensor' AND json_extract(e.value, '$.scope') IN ('die', 'package')")


def die_sensors(conn):
    """Catalog ids of the die temperature probes the recorder knows; [] when the store has no sensor catalog."""
    try:
        return [r[0] for r in conn.execute(DIE_SENSORS_SQL) if r[0]]
    except Exception:            # no te_sensor_catalog (older store) or no JSON support: no fallback source
        return []


def _only_non_chip_zones(conn, session_id):
    """True when every thermal zone of the session is known not to be a chip (for example only a Wi-Fi card)."""
    from core.thermal.thermal_role_map import NOT_CHIP_ROLES
    if not _has_table(conn, "thermal_zones"):
        return False
    roles = [r[0] for r in conn.execute(
        "SELECT DISTINCT z.canonical_role FROM (SELECT DISTINCT zone_id FROM te_thermal_samples WHERE session_id = ?) s "
        "LEFT JOIN thermal_zones z ON z.zone_id = s.zone_id", (session_id,))]
    return bool(roles) and all(r in NOT_CHIP_ROLES for r in roles)


def samples(conn, session_id, run_ids=()):
    """([(timestamp_ns, temp_celsius, zone or sensor id, valid)], source) of the session.

    Zones come from both recorders: the session recorder (te_thermal_samples) and the run recorder
    (thermal_samples_v2) of the session's runs, which covers the model run where older session recorders paused.

    Thermal zones (te_thermal_samples) where the platform has a zone that may be a chip; otherwise the die probes in te_sensor_samples
    (platforms without thermal zones, such as macOS, whose recorder writes IOKit die sensors there)."""
    rows = conn.execute("SELECT timestamp_ns, temp_celsius, zone_id, coalesce(quality_flag, 'VALID') = 'VALID' "
                        "FROM te_thermal_samples WHERE session_id = ? ORDER BY timestamp_ns", (session_id,)).fetchall()
    if rows and not _only_non_chip_zones(conn, session_id):
        v2 = _run_zones(conn, run_ids)
        if not v2:
                return rows, "thermal zones (te_thermal_samples)"
        merged = sorted(rows + v2, key=lambda r: r[0])      # HeatSpan keeps the hottest fresh reading per cell
        return merged, "thermal zones (te %d + run recorder v2 %d)" % (len(rows), len(v2))
    ids = die_sensors(conn)
    if not ids:
        return [], "no thermal zones and no die sensors in the sensor catalog"
    rows = conn.execute("SELECT timestamp_ns, temp_celsius, catalog_id, coalesce(quality_flag, 'VALID') = 'VALID' "
                        "FROM te_sensor_samples WHERE session_id = ? AND catalog_id IN (%s) ORDER BY timestamp_ns"
                        % ",".join("?" * len(ids)), (session_id,) + tuple(ids)).fetchall()
    inrun = _run_die(conn, ids, run_ids)
    if inrun:      # the session recorder hands over to the run recorder during model runs (B25)
        merged = sorted(rows + inrun, key=lambda r: r[0])
        return merged, "die sensors (te_sensor_samples %d + in run %d, %d probes from the sensor catalog)" % (
            len(rows), len(inrun), len(ids))
    return rows, "die sensors (te_sensor_samples, %d probes from the sensor catalog)" % len(ids)


def _run_die(conn, ids, run_ids):
    """In run die readings of the session's runs: thermal_samples.sensors_json through te_v_sensor_timeline.

    A run row without a quality word counts as VALID when it has a value (the rule of analysis/series.py)."""
    if not ids or not run_ids:
        return []
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'te_v_sensor_timeline'").fetchone() is None:
        return []
    return conn.execute(
        "SELECT timestamp_ns, temp_celsius, catalog_id, coalesce(quality_flag, CASE WHEN temp_celsius IS NOT NULL "
        "THEN 'VALID' END) = 'VALID' FROM te_v_sensor_timeline WHERE source_phase = 'run' AND run_id IN (%s) "
        "AND catalog_id IN (%s) ORDER BY timestamp_ns" % (",".join("?" * len(run_ids)), ",".join("?" * len(ids))),
        tuple(run_ids) + tuple(ids)).fetchall()


COVERAGE_FLOOR = 0.9      # HeatSpan law A7: below it a window's thermal values are unreliable
THERMAL_KEYS = ("start_c", "peak_c", "rise_c", "heat_rate_c_s", "time_to_peak_s", "above_85_s", "above_92_s", "teg",
                "teg_pos", "tcg_isolated", "tcg_allocated", "z", "v_s", "recovery_fall_c", "prev_peak_c")
# below the coverage floor (master, 2026-12-28): single readings stay numbers; exposure and cycling stay numbers with
# reliable = 0 (shown muted, never in a total or a ranking); everything a gap can distort becomes the label
KEPT_BELOW_FLOOR = ("start_c", "peak_c", "above_85_s", "above_92_s", "prev_peak_c", "teg", "tcg_isolated", "tcg_allocated")


def unreliable(v):
    """"unreliable (coverage N%)" when a window's coverage is under the floor, else None (never shown as a number)."""
    if v is None or v.coverage is None or v.coverage >= COVERAGE_FLOOR:
        return None
    return "unreliable (coverage %d%%)" % round(100 * v.coverage)


def session_unreliable(acc):
    """"unreliable (coverage N%)" with the lowest goal coverage when any goal of the session is under the floor;
    then no session total (TEG, TCG, TESG, TCSG) is shown as a number (master, 2026-12-20)."""
    if acc is None:
        return None
    covs = [w.coverage for w in acc.windows if w.kind == "goal" and w.coverage is not None]
    if not covs or min(covs) >= COVERAGE_FLOOR:
        return None
    return "unreliable (coverage %d%%)" % round(100 * min(covs))


def run_spans(conn, run_ids, s0):
    """{run: (t0 s, t1 s)} from run_boundary_reads marks t0 and t1, seconds from the session start: the model runs."""
    if not run_ids:
        return {}
    ids = tuple(int(r) for r in run_ids)
    rows = conn.execute("SELECT run_id, min(CASE WHEN mark = 't0' THEN mark_wall_ns END), "
                        "max(CASE WHEN mark = 't1' THEN mark_wall_ns END) FROM run_boundary_reads "
                        "WHERE run_id IN (%s) GROUP BY run_id" % ",".join("?" * len(ids)), ids)
    return {r[0]: ((r[1] - s0) / 1e9, (r[2] - s0) / 1e9) for r in rows if r[1] is not None and r[2] is not None}


def goal_runs(info, gid):
    """(model run seconds or None, [(t0, t1)]) of a goal's runs. The goal and attempt spans also hold harness waits
    (the guard's 30 s rest_wait between goals, or the scheduled pause that replaces it); spans are not changed."""
    spans = [info.get("run_span", {}).get((w.attrs or {}).get("run_id")) for w in info["windows"]
             if w.kind == "attempt" and w.parent == gid]
    spans = [s for s in spans if s]
    return (sum(b - a for a, b in spans) if spans else None), spans


def goal_energy(conn, goal_ids):
    """{goal id: {energy column: value in uJ}}: every *_uj column of goal_execution as stored (NULL stays None).

    Raw fields only, for the leaderboard's energy choice; the thermal pages pick none."""
    if not goal_ids or not _has_table(conn, "goal_execution"):
        return {}
    cols = [r[1] for r in conn.execute("PRAGMA table_info(goal_execution)") if r[1].endswith("_uj")]
    if not cols:
        return {}
    ids = tuple(int(g) for g in goal_ids)
    rows = conn.execute("SELECT goal_id, %s FROM goal_execution WHERE goal_id IN (%s)" % (
        ", ".join(cols), ",".join("?" * len(ids))), ids)
    return {r[0]: dict(zip(cols, r[1:])) for r in rows}


def _run_zones(conn, run_ids):
    """Zone samples of the run recorder for these runs; [] when the table or the runs are absent."""
    if not run_ids or not _has_table(conn, "thermal_samples_v2"):
        return []
    cols = {r[1] for r in conn.execute("PRAGMA table_info(thermal_samples_v2)")}
    if not {"run_id", "timestamp_ns", "temp_celsius", "zone_id"} <= cols:
        return []                     # older layout: the run recorder is skipped, te alone is used
    ids = tuple(int(r) for r in run_ids)
    return conn.execute("SELECT timestamp_ns, temp_celsius, zone_id, coalesce(quality_flag, 'VALID') = 'VALID' "
                        "FROM thermal_samples_v2 WHERE run_id IN (%s)" % ",".join("?" * len(ids)), ids).fetchall()


def _success(rows, has_vc):
    """Goal verdict from its attempts: verified_correct when stored, else outcome; None when unscored."""
    rows = [r for r in rows if not r.get("infra")]          # never judged: infrastructure or verifier failure
    if not rows:
        return None
    if has_vc and any(r["vc"] is not None for r in rows):
        return any(r["vc"] == 1 for r in rows)
    outs = [str(r["outcome"] or "").lower() for r in rows]
    if any(o == "success" for o in outs) or any(r["win"] == 1 for r in rows):
        return True
    if outs and all(o in ("failure", "fail") for o in outs):
        return False
    return None


def _has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (name,)).fetchone() is not None


def goal_info(conn, goal_ids):
    """{goal: {task, category, goal_type, difficulty, description, exp_id, model, provider}} from goal_execution,
    task_categories and experiments; {} where the store lacks them."""
    if not goal_ids or not _has_table(conn, "goal_execution"):
        return {}
    cat = _has_table(conn, "task_categories")
    q = ("SELECT g.goal_id, g.task_id, %s, g.goal_type, g.difficulty_level, g.goal_description, g.exp_id "
         "FROM goal_execution g %s WHERE g.goal_id IN (%s)" % (
             "c.category" if cat else "NULL", "LEFT JOIN task_categories c ON c.task_id = g.task_id" if cat else "",
             ",".join("?" * len(goal_ids))))
    out = {r[0]: {"task": r[1], "category": r[2], "goal_type": r[3], "difficulty": r[4], "description": r[5], "exp_id": r[6]}
           for r in conn.execute(q, goal_ids)}
    exps = sorted({v["exp_id"] for v in out.values() if v["exp_id"] is not None})
    if exps and _has_table(conn, "experiments"):
        m = {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT exp_id, model_name, provider FROM experiments WHERE exp_id IN (%s)" % ",".join("?" * len(exps)), exps)}
        for v in out.values():
            v["model"], v["provider"] = m.get(v["exp_id"], (None, None))
    return out


def summary(ws, info_runs, s0, s1, w0, w1):
    """Counts of the session for the summary panel: goals by class, attempts, retries, runs, kinds, experiments."""
    goals = [w for w in ws if w.kind == "goal"]
    att = [w for w in ws if w.kind == "attempt"]
    done = [g for g in goals if g.attrs.get("completed")]
    kinds = {}
    for g in goals:
        k = (g.attrs.get("task"), g.attrs.get("category"), g.attrs.get("goal_type"), g.attrs.get("difficulty"))
        e = kinds.setdefault(k, [0, 0, 0, 0, 0])     # goals, completed, correct, wrong, retries
        e[0] += 1
        e[1] += 1 if g.attrs.get("completed") else 0
        e[2] += 1 if g.success is True else 0
        e[3] += 1 if g.attrs.get("completed") and g.success is False else 0
        e[4] += max(g.attrs.get("attempts", 1) - 1, 0)
    exps = {}
    for g in goals:
        if g.attrs.get("exp_id") is not None:
            exps[g.attrs["exp_id"]] = (g.attrs.get("model"), g.attrs.get("provider"))
    return {"goals": len(goals), "completed": len(done), "correct": sum(1 for g in goals if g.success is True),
            "wrong": sum(1 for g in done if g.success is False), "unverdicted": sum(1 for g in done if g.success is None),
            "failed_midway": len(goals) - len(done), "attempts": len(att),
            "retries": sum(max(g.attrs.get("attempts", 1) - 1, 0) for g in goals), "runs": len(info_runs),
            "recorded_s": (s1 - s0) / 1e9, "workload_s": None if w0 is None or w1 is None else (w1 - w0) / 1e9,
            "kinds": sorted(([k, v] for k, v in kinds.items()), key=lambda x: -x[1][0]),
            "experiments": sorted(exps.items()), "models": _models(exps)}


def _models(exps):
    """[(model, provider, [exp ids])]: experiments grouped by the model they ran."""
    by = {}
    for e, mp in exps.items():
        by.setdefault(mp, []).append(e)
    return [(m, p, sorted(ids)) for (m, p), ids in sorted(by.items(), key=lambda x: str(x[0]))]


def exp_range(ids):
    """'1077 to 1085 (9)' for a contiguous run of ids, else a short list."""
    if not ids:
        return ""
    if ids == list(range(ids[0], ids[-1] + 1)) and len(ids) > 2:
        return "%s to %s (%d)" % (ids[0], ids[-1], len(ids))
    return ", ".join(map(str, ids[:6])) + (" and %d more" % (len(ids) - 6) if len(ids) > 6 else "")


def window_label(w, attrs):
    """Display name: goal N, or attempt K (id A, run R)."""
    if w.kind == "attempt":
        return "attempt %s (id %s, run %s)" % (attrs.get("attempt_number", "?"), w.id.split(":")[-1], attrs.get("run_id", "?"))
    return w.id.replace(":", " ")


def windows(conn, session_id, run_ids):
    """(heatspan Windows, notes) of the session in seconds since its start_ns."""
    s0, s1, ws, we = _session(conn, session_id)
    sec = lambda ns: (ns - s0) / 1e9
    notes = []
    cols = [r[1] for r in conn.execute("PRAGMA table_info(goal_attempt)")]
    has_vc = "verified_correct" in cols
    from core.validation import thermal_laws as tl
    unscored = set(tl.load_catalog().get("unscored_failure_causes") or [])
    extra = ", %s" % ", ".join(c if c in cols else "NULL" for c in ("failure_type", "failure_cause", "completed"))
    q = ("SELECT goal_id, attempt_id, run_id, attempt_number, is_winning, outcome, started_at_ns, finished_at_ns%s "
         "FROM v_goal_attempt WHERE run_id IN (%s) ORDER BY started_at_ns" % (extra + (", verified_correct" if has_vc else ""),
                                                                             ",".join("?" * len(run_ids))))
    if not _has_table(conn, "v_goal_attempt"):    # stores before v152 have no view and nothing it would exclude
        q = q.replace("FROM v_goal_attempt", "FROM goal_attempt")
    goals = {}
    out = []
    for r in conn.execute(q, run_ids).fetchall() if run_ids else []:
        if r[6] is None or r[7] is None:
            notes.append("attempt %s has no start or end time; left out" % r[1])
            continue
        a = {"gid": r[0], "aid": r[1], "run": r[2], "num": r[3], "win": r[4], "outcome": r[5], "a": r[6], "b": r[7],
             "vc": r[11] if has_vc else None, "infra": bool({r[8], r[9]} & unscored),
             "done": (r[10] == 1) if r[10] is not None else (r[5] is not None and not ({r[8], r[9]} & unscored))}
        goals.setdefault(r[0], []).append(a)
    n_infra = sum(1 for rows in goals.values() for x in rows if x["infra"])
    if n_infra:
        notes.append("%d attempt(s) failed by %s: never judged, so unscored" % (n_infra, "/".join(sorted(unscored))))
    if not has_vc:
        notes.append("goal_attempt has no verified_correct in this store; goal success taken from outcome")
    info = goal_info(conn, list(goals))
    spans = []
    for gid, rows in goals.items():
        ok = _success(rows, has_vc)
        a, b = min(x["a"] for x in rows), max(x["b"] for x in rows)
        out.append(heatspan.Window("goal:%s" % gid, sec(a), sec(b), "goal", ok,
                                   attrs=dict(info.get(gid, {}), completed=any(x["done"] for x in rows),
                                              attempts=len(rows))))
        spans.append((a, b))
        for x in rows:
            out.append(heatspan.Window("attempt:%s" % x["aid"], sec(x["a"]), sec(x["b"]), "attempt",
                                       None if x["outcome"] is None or x["infra"] else str(x["outcome"]).lower() == "success",
                                       "goal:%s" % gid, attrs={"run_id": x["run"], "attempt_number": x["num"]}))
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


BASELINE_T2_C = 60.0          # second baseline of the two run form for Z and V (master reply to ASK 46.19)
BASELINE_FREE_T1_C = 50.0     # first baseline when the machine has none; Z and V do not depend on it


def _laws_yaml():
    """(parsed config/thermal_laws.yaml, first 12 hex of its sha256)."""
    import hashlib
    import yaml
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(os.path.join(root, "config", "thermal_laws.yaml"), "rb") as fh:
        raw = fh.read()
    return yaml.safe_load(raw), hashlib.sha256(raw).hexdigest()[:12]


def _utc_ns(text):
    """ns since the epoch of an ISO time such as 2026-11-30T11:15:00Z."""
    from datetime import datetime
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1e9)


def machine_baseline(conn, run_ids, start_ns):
    """(baseline_c or None, source) from the yaml baselines block, by machine and era, never by session."""
    from core.validation import thermal_platforms as tp
    cfg, digest = _laws_yaml()
    names = sorted({p["name"] for p in tp.runs_platform(conn, list(run_ids)).values()}) or ["unknown"]
    if len(names) != 1:
        return None, "missing_baseline: runs on several machines (%s); yaml %s" % (", ".join(names), digest)
    for b in cfg.get("baselines") or []:
        lo, hi = b.get("era_from_utc"), b.get("era_to_utc")
        if b.get("machine") != names[0]:
            continue
        if (lo and start_ns < _utc_ns(lo)) or (hi and start_ns >= _utc_ns(hi)):
            continue
        key = "%s %s era" % (names[0], b.get("era"))
        if b.get("value_c") is None:
            return None, "missing_baseline: %s (%s); yaml %s" % (key, b.get("source"), digest)
        return float(b["value_c"]), "%s (%s); yaml %s" % (key, b.get("source"), digest)
    return None, "missing_baseline: no baseline for machine %s; yaml %s" % (names[0], digest)


def zv(trace, ws, session, view, t1):
    """{window id or "session": (Z, V) or None}: baseline free, X(Tb) = Z - AF(Tb) V exactly.

    Two HeatSpan runs on the same trace and masks, at baselines t1 and BASELINE_T2_C; V = (X1 - X2) / (AF2 - AF1),
    Z = X1 + AF1 V (V is the valid seconds, Z the integral of AF over them)."""
    from heatspan.exposure import accel
    accs = [heatspan.account(replace(trace, params=replace(trace.params, baseline_c=tb)), ws, session=session, view=view)
            for tb in (t1, BASELINE_T2_C)]
    a1, a2 = float(accel(t1, trace.params)), float(accel(BASELINE_T2_C, trace.params))

    def one(x1, x2):
        if x1 is None or x2 is None:
            return None
        v = (x1 - x2) / (a2 - a1)
        return x1 + a1 * v, v

    out = {"session": one(accs[0].exposure, accs[1].exposure)}
    second = {w.id: w.exposure for w in accs[1].windows}
    for w in accs[0].windows:
        out[w.id] = one(w.exposure, second.get(w.id))
    return out


def exposure_at(pair, tb, params):
    """Exposure at baseline tb from a (Z, V) pair; None without a pair."""
    from heatspan.exposure import accel
    if not pair:
        return None
    return pair[0] - float(accel(tb, params)) * pair[1]


def account(conn, session_id, run_ids, view="goal"):
    """(heatspan Account, info) of one thermal session; info has baseline, its source, notes and the inputs."""
    if heatspan is None:
        raise RuntimeError(MISSING)
    s0, s1, w0, w1 = _session(conn, session_id)
    base, base_source = machine_baseline(conn, run_ids, s0)
    idle, idle_source = baseline_c(conn, session_id)          # loaded idle: shown, never in the integral
    params = replace(heatspan.DEFAULT, baseline_c=base)
    rows, source = samples(conn, session_id, run_ids)
    t = [(r[0] - s0) / 1e9 for r in rows]
    zones = sorted({r[2] for r in rows})
    trace = heatspan.from_zones(t, [r[1] for r in rows], [r[2] for r in rows], params,
                                valid=[bool(r[3]) for r in rows], origin="none", expected_zones=zones)
    ws, notes = windows(conn, session_id, run_ids)
    energy = goal_energy(conn, [w.id.split(":", 1)[1] for w in ws if w.kind == "goal"])   # raw fields for the leaderboard
    run_span = run_spans(conn, run_ids, s0)        # model runs; goal minus runs = harness waits (guard rest_wait)
    notes.insert(0, "temperature source: " + source)
    if session_bounds(conn, session_id)[4]:
        notes.insert(0, "aborted session, bounded by its recording (end: next session start or last sample; workload from its first run)")
    session = (0.0, (s1 - s0) / 1e9)
    acc = heatspan.account(trace, ws, session=session, view=VIEWS[view])
    pairs = zv(trace, ws, session, VIEWS[view], base if base is not None else BASELINE_FREE_T1_C)
    notes.insert(1, "baseline: %s, %s" % ("none" if base is None else "%s C" % base, base_source))
    notes.insert(2, "loaded idle: %s C (%s); shown only, never in the exposure integral" % (idle, idle_source))
    if pairs.get("session") and idle is not None:
        x = exposure_at(pairs["session"], idle, trace.params)
        notes.insert(3, "baseline free: Z %.6f, V %.3f s; exposure at loaded idle %.1f C = %.2f, per successful goal %s" % (
            pairs["session"][0], pairs["session"][1], idle, x, "%.2f" % (x / acc.n_success) if acc.n_success else "n/a"))
    n_completed = sum(1 for w in ws if w.kind == "goal" and w.attrs.get("completed"))
    info = {"trace_t": trace.t.tolist(), "trace_y": trace.y.tolist(), "duration_s": (s1 - s0) / 1e9, "n_completed": n_completed, "summary": summary(ws, run_ids, s0, s1, w0, w1), "baseline_c": base, "baseline_source": base_source, "loaded_idle_c": idle, "loaded_idle_source": idle_source, "zv": pairs, "trace": trace, "energy": energy, "run_span": run_span, "notes": notes, "view": view, "zones": zones,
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


GOAL_COLUMNS = (
    "session", "goal", "task", "category", "goal_type", "difficulty", "model", "engine", "attempts",
    "completed", "verified", "stop_breached", "start_s", "length_s", "run_s", "harness_wait_s", "start_c", "peak_c", "rise_c", "heat_rate_c_s", "time_to_peak_s",
    "above_85_s", "above_92_s", "teg", "teg_pos", "tcg_isolated", "tcg_allocated", "z", "v_s", "recovery_fall_c",
    "coverage", "reliable", "reason", "prev_peak_c", "prev_length_s", "prev_pause_s", "before_cleaning",
    "baseline_c", "baseline_source", "loaded_idle_c", "heatspan", "params_hash", "yaml_hash")
CLEANED_FROM_UTC = "2026-11-30T11:15:00Z"      # GB10 cooler cleaning (NOTES_leaderboard_spec point 5)


def _cell(x, nd=6):
    """CSV cell: blank for None (never 0), rounded floats, 1/0 for booleans."""
    if x is None:
        return ""
    if isinstance(x, bool):
        return 1 if x else 0
    if isinstance(x, float):
        return round(x, nd)
    return x


def goal_rows(acc, info, session_id):
    """One dict per goal window, in time order, with GOAL_COLUMNS keys."""
    vals = {w.id: w for w in acc.windows}
    goals = sorted((w for w in info["windows"] if w.kind == "goal"), key=lambda w: w.start)
    before = info["start_ns"] < _utc_ns(CLEANED_FROM_UTC)
    yaml_hash = _laws_yaml()[1]
    out, prev = [], None
    for g in goals:
        v, a, pair = vals.get(g.id), g.attrs or {}, (info.get("zv") or {}).get(g.id)
        pv = vals.get(prev.id) if prev else None
        above = (v.above_s or {}) if v else {}
        run_s, _ = goal_runs(info, g.id)
        out.append({
            "session": session_id, "goal": g.id.split(":", 1)[-1], "task": a.get("task"), "category": a.get("category"),
            "goal_type": a.get("goal_type"), "difficulty": a.get("difficulty"), "model": a.get("model"),
            "engine": a.get("provider"), "attempts": a.get("attempts"), "completed": a.get("completed"),
            "verified": g.success,
            "stop_breached": bool(set(info.get("breached_runs", [])) & {(x.attrs or {}).get("run_id")
                                  for x in info["windows"] if x.kind == "attempt" and x.parent == g.id}),
            "start_s": g.start, "length_s": g.end - g.start,
            "run_s": run_s, "harness_wait_s": None if run_s is None else (g.end - g.start) - run_s,
            "start_c": v and v.start_c, "peak_c": v and v.peak_c, "rise_c": v and v.rise_c,
            "heat_rate_c_s": v and v.heat_rate_c_s, "time_to_peak_s": v and v.time_to_peak_s,
            "above_85_s": above.get("85"), "above_92_s": above.get("92"),
            "teg": v and v.exposure, "teg_pos": v and v.exposure_pos,
            "tcg_isolated": v and v.cycling_isolated, "tcg_allocated": v and v.cycling_allocated,
            "z": pair[0] if pair else None, "v_s": pair[1] if pair else None,
            "recovery_fall_c": v and v.recovery_fall_c, "coverage": v and v.coverage, "reliable": v and v.reliable,
            "reason": (v and v.reason) or None,
            "prev_peak_c": pv and pv.peak_c, "prev_length_s": (prev.end - prev.start) if prev else None,
            "prev_pause_s": (g.start - prev.end) if prev else None, "before_cleaning": before,
            "baseline_c": info.get("baseline_c"), "baseline_source": info.get("baseline_source"),
            "loaded_idle_c": info.get("loaded_idle_c"), "heatspan": acc.version, "params_hash": acc.params_hash,
            "yaml_hash": yaml_hash})
        bad = unreliable(v)

        if bad:

            for k in THERMAL_KEYS:

                if k not in KEPT_BELOW_FLOOR:

                    out[-1][k] = bad
        prev = g
    return out


def goals_csv(acc, info, folder, session_id):
    """Write folder/goals.csv; returns a one line summary."""
    rows = goal_rows(acc, info, session_id)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "goals.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        energy = info.get("energy") or {}
        ecols = sorted({c for e in energy.values() for c in e})       # raw energy fields, uJ
        w.writerow(GOAL_COLUMNS + tuple(ecols))
        for r in rows:
                e = energy.get(int(r["goal"]), {}) if str(r["goal"]).isdigit() else {}
                w.writerow([_cell(r[c]) for c in GOAL_COLUMNS] + [_cell(e.get(c)) for c in ecols])
    return "%s/goals.csv (%d goals, %d verified correct)" % (folder, len(rows), sum(1 for r in rows if r["verified"]))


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
            laws[v.id][1].append((sid, v.left, v.right, status.get(v.status, tl.UNCHECKED), (1.0 if d is None else d) if v.status == "fails" else 0.0))
    return [(laws[i][0], laws[i][1], None) for i in order], errors


def sqlite3_error():
    import sqlite3
    return sqlite3.Error
