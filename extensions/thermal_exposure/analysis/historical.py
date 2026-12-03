"""
Run-level reanalysis of old stores (existing-data analysis and sensor-choice check).

Old stores have no idle temperature and nothing between runs, so every temperature result is
"relative to run start", never "above idle". Runs shared by several attempts are analysed once,
at run level; one run's energy is never given to each of its attempts.

  within_run     energy during the run (rails or GPU energy), temperature rise relative to the
                 run's first reading, start temperature as a covariate
  sensor_choice  each distinct zone against the zone mean and the GPU temperature; copies of one
                 zone (identical series) are reported separately from distinct zones
"""
import numpy as np

from . import exposure as X
from . import store as ST

LABEL = "relative to run start (run-level only)"
METHOD_WITHIN = "historical_within_run_v1"
METHOD_SENSORS = "historical_sensor_choice_v1"


def _runs(con):
    return con.execute("SELECT run_id, workflow_type, start_time_ns, end_time_ns FROM runs "
                       "WHERE start_time_ns IS NOT NULL AND end_time_ns IS NOT NULL ORDER BY run_id").fetchall()


def _zones(con, run_id):
    rows = con.execute("SELECT zone_id, timestamp_ns, temp_celsius, quality_flag FROM thermal_samples_v2 "
                       "WHERE run_id=? ORDER BY timestamp_ns", (run_id,)).fetchall()
    z = {}
    for zid, t, v, q in rows:
        z.setdefault(zid, ([], [], []))
        z[zid][0].append(t), z[zid][1].append(np.nan if v is None else v), z[zid][2].append(q == "VALID")
    return {k: (np.array(a, dtype=np.int64), np.array(b, dtype=float), np.array(c)) for k, (a, b, c) in z.items()}


def _rail_energy_j(con, run_id, rail_ids, start, end, max_interval_s):
    total = 0.0
    found = False
    for rid in rail_ids:
        rows = con.execute("SELECT timestamp_ns, power_mw FROM power_rail_samples WHERE run_id=? AND rail_id=? "
                           "ORDER BY timestamp_ns", (run_id, rid)).fetchall()
        if len(rows) < 2:
            continue
        t = np.array([r[0] for r in rows], dtype=np.int64)
        p = np.array([np.nan if r[1] is None else r[1] / 1e3 for r in rows])
        e, _, _ = X.integrate_trapz(t, p, np.isfinite(p), start, end, max_interval_s)
        total += e
        found = True
    return total if found else None


def within_run(con_src, con_out, run_id, source_name, rail_ids, max_interval_s=0.2):
    ST.register_method(con_out, METHOD_WITHIN, "1", "Run energy and temperature rise relative to run start",
                       {"label": LABEL})
    for rid, wf, s, e in _runs(con_src):
        zones = _zones(con_src, rid)
        energy = _rail_energy_j(con_src, rid, rail_ids, s, e, max_interval_s)
        rows = [("energy", energy, "J")]
        for zid, (t, v, ok) in zones.items():
            vv = v[ok]
            if len(vv) < 2:
                continue
            rows += [("start_temp_zone:%d" % zid, float(vv[0]), "C"),
                     ("max_rise_zone:%d" % zid, float(np.max(vv) - vv[0]), "C"),
                     ("integral_rise_zone:%d" % zid,
                      X.integrate_hold(t, v - vv[0], ok, s, e, 2.0)[0], "C s")]
        for q, val, unit in rows:
            subject = q.split("_zone:")[1] if "_zone:" in q else "run"
            ST.insert(con_out, "te_historical_result", dict(
                analysis_run_id=run_id, source_store=source_name, run_id=rid, workflow=wf,
                subject="zone:" + subject if subject != "run" else "run", quantity=q.split("_zone:")[0],
                value=val, unit=unit, label=LABEL, method_id=METHOD_WITHIN))
    con_out.commit()


def sensor_choice(con_src, con_out, run_id, source_name):
    """Per run: each zone's mean minus the zone mean, and whether zones are copies of one another."""
    ST.register_method(con_out, METHOD_SENSORS, "1", "Zone against zone mean; distinct zones vs copies",
                       {"copies": "all zone series identical within a run"})
    for rid, wf, s, e in _runs(con_src):
        zones = _zones(con_src, rid)
        if len(zones) < 2:
            continue
        means = {z: float(np.nanmean(v[ok])) for z, (t, v, ok) in zones.items() if ok.any()}
        series = [tuple(np.round(v[ok], 3)) for _, (t, v, ok) in sorted(zones.items())]
        copies = all(x == series[0] for x in series)
        zm = float(np.mean(list(means.values())))
        kind = "zone_mean_of_copies" if copies else "zone_mean_of_distinct_zones"
        ST.insert(con_out, "te_historical_result", dict(
            analysis_run_id=run_id, source_store=source_name, run_id=rid, workflow=wf, subject="zone_mean",
            quantity=kind, value=zm, unit="C", label=LABEL, method_id=METHOD_SENSORS))
        for z, m in means.items():
            ST.insert(con_out, "te_historical_result", dict(
                analysis_run_id=run_id, source_store=source_name, run_id=rid, workflow=wf, subject="zone:%d" % z,
                quantity="mean_minus_zone_mean", value=m - zm, unit="C", label=LABEL, method_id=METHOD_SENSORS))
        g = con_src.execute("SELECT AVG(temperature_c) FROM gpu_samples WHERE run_id=?", (rid,)).fetchone()[0]
        if g is not None:
            ST.insert(con_out, "te_historical_result", dict(
                analysis_run_id=run_id, source_store=source_name, run_id=rid, workflow=wf, subject="gpu:0",
                quantity="mean_minus_zone_mean", value=float(g) - zm, unit="C", label=LABEL,
                method_id=METHOD_SENSORS))
    con_out.commit()
