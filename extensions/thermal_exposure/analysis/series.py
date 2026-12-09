"""
One time line per channel and sensor for a recording session.

The recorder does not sample during runs: inside a run the samples are in the
per-run tables (thermal_samples_v2, gpu_samples, power_rail_samples), between
runs in the recorder's tables (te_thermal_samples, te_gpu_temp_samples,
te_power_rail_samples, te_sensor_samples, te_energy_samples). Both use the
same time base (session wall time at open plus monotonic time), so the two
parts are joined by time. Invalid rows are kept with valid=False; nothing is
interpolated. Per-run samples are used only inside gaps of the recorder's part, after the
clock check below (method session_hole_fill_from_run, v1); each Series carries .fill.

Keys (the same names the idle windows use):
  zone:<zone_id>        Linux thermal zone
  gpu:<gpu_index>       GPU temperature (whole degrees on NVIDIA)
  catalog:<catalog_id>  catalog sensor (te_v_sensor_timeline: thermal_samples.sensors_json in runs,
                        te_sensor_samples between runs)
  rail:<rail_id>        power rail, mW
  domain:<domain_id>    energy counter, uJ (between runs only)
"""
import numpy as np


class Series:
    """Samples of one key: t_ns (int64), value (float, NaN when missing), valid (bool), inside_run (bool)."""

    def __init__(self, key, t_ns, value, valid, inside_run, kind):
        order = np.argsort(t_ns, kind="stable")
        t = np.asarray(t_ns, dtype=np.int64)[order]
        keep = np.ones(len(t), dtype=bool)
        if len(t) > 1:
            keep[1:] = t[1:] != t[:-1]
        self.key = key
        self.kind = kind                       # "temperature_c", "power_mw", "energy_uj"
        self.t_ns = t[keep]
        self.value = np.asarray(value, dtype=float)[order][keep]
        self.valid = np.asarray(valid, dtype=bool)[order][keep] & np.isfinite(self.value)
        self.inside_run = np.asarray(inside_run, dtype=bool)[order][keep]
        self.fill = dict(_NO_FILL)

    def __len__(self):
        return len(self.t_ns)

    def window(self, start_ns, end_ns):
        m = (self.t_ns >= start_ns) & (self.t_ns <= end_ns)
        s = Series.__new__(Series)
        s.key, s.kind = self.key, self.kind
        s.t_ns, s.value, s.valid, s.inside_run = self.t_ns[m], self.value[m], self.valid[m], self.inside_run[m]
        s.fill = getattr(self, "fill", dict(_NO_FILL))
        return s

    def t_s(self, origin_ns):
        return (self.t_ns - origin_ns) / 1e9

    def gaps(self, max_interval_s):
        """(start_ns, end_ns) of intervals between valid samples longer than max_interval_s."""
        t = self.t_ns[self.valid]
        if len(t) < 2:
            return []
        d = np.diff(t) / 1e9
        idx = np.nonzero(d > max_interval_s)[0]
        return [(int(t[i]), int(t[i + 1])) for i in idx]

    def coverage(self, start_ns, end_ns, max_interval_s):
        """Share of [start, end] covered by valid data: intervals between valid samples up to max_interval_s count."""
        if end_ns <= start_ns:
            return 0.0
        t = self.t_ns[self.valid & (self.t_ns >= start_ns) & (self.t_ns <= end_ns)]
        if len(t) < 2:
            return 0.0
        d = np.diff(t)
        covered = d[d <= max_interval_s * 1e9].sum()
        return float(min(1.0, covered / (end_ns - start_ns)))


def _rows(con, sql, args):
    return con.execute(sql, args).fetchall()


def session_window(con, session_id):
    r = con.execute("SELECT start_ns, end_ns, workload_start_ns, workload_end_ns, pre_window_ns, status, "
                    "cooldown_status, profile_id, pacing_plugin, pacing_params_json, machine_profile "
                    "FROM te_session WHERE session_id=?", (session_id,)).fetchone()
    if r is None:
        raise KeyError("no te_session %s" % session_id)
    keys = ("start_ns", "end_ns", "workload_start_ns", "workload_end_ns", "pre_window_ns", "status",
            "cooldown_status", "profile_id", "pacing_plugin", "pacing_params_json", "machine_profile")
    return dict(zip(keys, r))


def runs_in_window(con, start_ns, end_ns):
    """Runs overlapping [start, end] (the run row times can sit a little outside the plan label)."""
    return [dict(run_id=r[0], start_ns=r[1], end_ns=r[2], completion_tokens=r[3], workflow=r[4])
            for r in _rows(con, "SELECT run_id, start_time_ns, end_time_ns, completion_tokens, workflow_type FROM runs "
                                "WHERE start_time_ns < ? AND end_time_ns > ? ORDER BY start_time_ns",
                           (end_ns, start_ns))]


def _ids(runs):
    return [r["run_id"] for r in runs] or [-1]


def load(con, session_id, key, fill_gap_s=None, max_spread_ms=None):
    """Series for one key over the whole session (runs inside it plus between runs)."""
    w = session_window(con, session_id)
    end = w["end_ns"] or 2 ** 62
    run_ids = _ids(runs_in_window(con, w["start_ns"], end))
    ph = ",".join("?" * len(run_ids))
    kind, ident = key.split(":", 1)
    rows_in, rows_out = [], []
    if kind == "zone":
        zid = int(ident)
        rows_in = _rows(con, "SELECT timestamp_ns, temp_celsius, quality_flag FROM thermal_samples_v2 "
                             "WHERE zone_id=? AND run_id IN (%s)" % ph, [zid] + run_ids)
        rows_out = _rows(con, "SELECT timestamp_ns, temp_celsius, quality_flag FROM te_thermal_samples "
                              "WHERE zone_id=? AND session_id=?", (zid, session_id))
        unit = "temperature_c"
    elif kind == "gpu":
        g = int(ident)
        rows_in = _rows(con, "SELECT sample_end_ns, temperature_c, CASE WHEN temperature_c IS NULL THEN 'MISSING' "
                             "ELSE 'VALID' END FROM gpu_samples WHERE gpu_index=? AND run_id IN (%s)" % ph,
                        [g] + run_ids)
        rows_out = _rows(con, "SELECT timestamp_ns, temperature_c, quality_flag FROM te_gpu_temp_samples "
                              "WHERE gpu_index=? AND session_id=?", (g, session_id))
        unit = "temperature_c"
    elif kind == "catalog":
        has_view = con.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='te_v_sensor_timeline'"
                               ).fetchone()
        if has_view:
            # run rows carry no quality word when sensor_quality_json is absent: a value then counts as VALID
            rows_in = _rows(con, "SELECT timestamp_ns, temp_celsius, CASE WHEN quality_flag IS NULL AND "
                                 "temp_celsius IS NOT NULL THEN 'VALID' ELSE quality_flag END FROM "
                                 "te_v_sensor_timeline WHERE source_phase='run' AND catalog_id=? AND run_id IN (%s)"
                            % ph, [ident] + run_ids)
        rows_out = _rows(con, "SELECT timestamp_ns, temp_celsius, quality_flag FROM te_sensor_samples "
                              "WHERE catalog_id=? AND session_id=?", (ident, session_id))
        unit = "temperature_c"
    elif kind == "rail":
        rid = int(ident)
        rows_in = _rows(con, "SELECT timestamp_ns, power_mw, CASE WHEN power_mw IS NULL THEN 'MISSING' "
                             "ELSE 'VALID' END FROM power_rail_samples WHERE rail_id=? AND run_id IN (%s)" % ph,
                        [rid] + run_ids)
        rows_out = _rows(con, "SELECT timestamp_ns, power_mw, quality_flag FROM te_power_rail_samples "
                              "WHERE rail_id=? AND session_id=?", (rid, session_id))
        unit = "power_mw"
    elif kind == "domain":
        rows_out = _rows(con, "SELECT timestamp_ns, energy_uj, quality_flag FROM te_energy_samples "
                              "WHERE domain_id=? AND session_id=?", (int(ident), session_id))
        unit = "energy_uj"
    else:
        raise ValueError("unknown key kind %r" % key)
    rows_in, fill = _fill_rows(con, session_id, rows_in, rows_out,
                               FILL_GAP_S if fill_gap_s is None else fill_gap_s,
                               FILL_MAX_SPREAD_MS if max_spread_ms is None else max_spread_ms)
    rows = [(r[0], r[1], r[2], True) for r in rows_in] + [(r[0], r[1], r[2], False) for r in rows_out]
    if not rows:
        s = Series(key, [], [], [], [], unit)
        s.fill = fill
        return s
    t, v, q, inside = zip(*rows)
    v = [np.nan if x is None else float(x) for x in v]
    s = Series(key, t, v, [x == "VALID" for x in q], inside, unit)
    s.fill = fill
    return s


def resolve_key(con, logical, profile):
    """Logical sensor or channel name from the machine profile -> series key, using discovered ids."""
    for s in profile.get("sensors", []):
        if s["name"] == logical:
            if s["source_table"] == "thermal_samples_v2":
                r = con.execute("SELECT zone_id FROM thermal_zones WHERE zone_type=? AND zone_index=?",
                                (s["zone_type"], s["zone_index"])).fetchone()
                if r is None:
                    raise KeyError("zone %s %s not discovered" % (s["zone_type"], s["zone_index"]))
                return "zone:%d" % r[0]
            if s["source_table"] == "gpu_samples":
                return "gpu:%d" % s["gpu_index"]
            if s["source_table"] == "catalog":
                return "catalog:%s" % s["catalog_id"]
    for c in profile.get("channels", []):
        if c["name"] == logical:
            if c["source_table"] == "power_rail_samples":
                r = con.execute("SELECT rail_id FROM power_rails WHERE rail_name=?", (c["source_key"],)).fetchone()
                if r is None:
                    raise KeyError("rail %s not discovered" % c["source_key"])
                return "rail:%d" % r[0]
            if c["source_table"] == "energy_sample_domains":
                return "domain:%s" % c["source_key"]
    raise KeyError("%s is not in the machine profile" % logical)


def span_attributes(con, span_id):
    out = {}
    for k, v, typ in con.execute("SELECT key, value_text, value_type FROM span_attributes WHERE span_id=?",
                                 (span_id,)):
        if typ == "float":
            out[k] = float(v)
        elif typ == "bool":
            out[k] = v == "true"
        elif typ == "int":
            out[k] = int(v)
        else:
            out[k] = v
    return out


def spans(con, kind, start_ns, end_ns):
    return [dict(span_id=r[0], name=r[1], start_ns=r[2], end_ns=r[3], status=r[4])
            for r in con.execute("SELECT span_id, name, start_ns, end_ns, status FROM spans WHERE kind=? "
                                 "AND vocabulary='thermal_session' AND start_ns >= ? AND start_ns <= ? "
                                 "ORDER BY start_ns", (kind, start_ns, end_ns))]


# ── hole fill from per-run samples (method session_hole_fill_from_run, v1) ────
# The recorder pauses during a run; the run's own tables hold those samples. A per-run sample is used only
# where the recorder's part has a gap longer than FILL_GAP_S (never where the recorder has a sample). Run
# times are wall clock; the recorder's time line is wall-at-open plus monotonic time. The offset between them
# comes from te_clock_anchor (wall - mono per anchor, relative to the first); a session whose offset spread
# exceeds FILL_MAX_SPREAD_MS, or with a stepped anchor, is not filled (status refused_unstable_offset).
METHOD_FILL = "session_hole_fill_from_run"
FILL_VERSION = "1"
FILL_GAP_S = 0.2
FILL_MAX_SPREAD_MS = 5.0
_NO_FILL = {"status": "not_needed", "offset_ms": None, "spread_ms": None, "anchors": 0,
            "run_kept": 0, "run_dropped": 0}
_BIG = np.iinfo(np.int64).max // 4


def _anchor_offset(con, session_id):
    """(offset_ns, spread_ms, stepped, n) from te_clock_anchor; (None, None, False, 0) without anchors."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='te_clock_anchor'").fetchone():
        return None, None, False, 0
    rows = con.execute("SELECT wall_ns, mono_ns, COALESCE(stepped, 0) FROM te_clock_anchor WHERE session_id=? "
                       "ORDER BY mono_ns", (session_id,)).fetchall()
    if not rows:
        return None, None, False, 0
    d = np.array([int(w) - int(m) for w, m, _ in rows], dtype=np.int64)
    rel = d - d[0]
    return (int(np.median(rel)), float((d.max() - d.min()) / 1e6), any(int(s or 0) for _, _, s in rows),
            len(rows))


def _fill_rows(con, session_id, rows_in, rows_out, gap_s, max_spread_ms):
    """Per-run rows kept for the fill (times moved to the session time line) and the fill record."""
    info = dict(_NO_FILL)
    if not rows_in:
        return [], info
    off_ns, spread_ms, stepped, n = _anchor_offset(con, session_id)
    info.update(offset_ms=None if off_ns is None else off_ns / 1e6, spread_ms=spread_ms, anchors=n)
    if n and (stepped or spread_ms > max_spread_ms):
        info.update(status="refused_unstable_offset", run_dropped=len(rows_in))
        return [], info
    tin = np.array([int(r[0]) for r in rows_in], dtype=np.int64) - (off_ns or 0)
    sess = np.sort(np.array([int(r[0]) for r in rows_out], dtype=np.int64))
    if len(sess):
        j = np.searchsorted(sess, tin, side="left")
        jc = np.minimum(j, len(sess) - 1)
        left = np.where(j > 0, sess[np.maximum(j - 1, 0)], -_BIG)
        right = np.where(j < len(sess), sess[jc], _BIG)
        exact = (j < len(sess)) & (sess[jc] == tin)
        keep = ~exact & ((right - left) > int(gap_s * 1e9))
    else:
        keep = np.ones(len(tin), dtype=bool)
    kept = [(int(tin[i]), r[1], r[2]) for i, r in enumerate(rows_in) if keep[i]]
    status = ("filled" if n else "filled_without_anchors") if kept else "not_needed"
    info.update(status=status, run_kept=len(kept), run_dropped=len(rows_in) - len(kept))
    return kept, info


def source_cols(series, start_ns, end_ns, max_interval_s, prefix):
    """Seconds of [start, end] covered from the recorder, from per-run samples, and still missing.

    An interval between consecutive valid samples counts when it is at most max_interval_s long (the same rule
    as the integrals) and is credited to the source of its first sample.
    """
    keys = ("%s_from_session_s" % prefix, "%s_from_run_s" % prefix, "%s_missing_s" % prefix)
    if end_ns is None or start_ns is None or end_ns <= start_ns:
        return dict.fromkeys(keys)
    window = (end_ns - start_ns) / 1e9
    t = series.t_ns[series.valid]
    src = series.inside_run[series.valid]
    if len(t) < 2:
        return dict(zip(keys, (0.0, 0.0, window)))
    tl, tr = t[:-1], t[1:]
    dur = np.minimum(tr, end_ns) - np.maximum(tl, start_ns)
    ok = (dur > 0) & ((tr - tl) <= max_interval_s * 1e9)
    run_s = float(dur[ok & src[:-1]].sum() / 1e9)
    sess_s = float(dur[ok & ~src[:-1]].sum() / 1e9)
    return dict(zip(keys, (sess_s, run_s, max(0.0, window - run_s - sess_s))))


def combine_status(statuses):
    """One fill status for a result from the statuses of the series it used."""
    st = [s for s in statuses if s]
    if "refused_unstable_offset" in st:
        return "refused_unstable_offset"
    if "filled" in st:
        return "filled"
    if "filled_without_anchors" in st:
        return "filled_without_anchors"
    return "not_needed"
