"""
Process attributed dynamic package energy: one rule for every window (attribution v4).

Contract: docs-src/mkdocs/source/research/attribution-model-contract.md

    A(W) = sum_i |I_i n W| / |I_i| * s_i * d_i
    d_i  = E_i - P_base * |I_i|                 signed: below idle stays negative
    s_i  = sum_j w_ij dp_j / sum_j w_ij db_j    w_ij = |I_i n J_j| / |J_j|
           dp process ticks, db busy (user + nice + system) ticks of tick sample J_j
    s_i unknown -> run share (inferred, duration counted); no run share -> unknown

I_i is a package reading. Readings written by EnergyCollector carry timestamp_ns = end
of the tick and interval_ns = time since the previous tick, so I_i = [ts - iv, ts).
Counter samples (energy_samples) carry their own start and end. The task, every
orchestration event and every gap use this one rule, so their parts add up exactly.

Author: Deepak Panigrahy. Date: 2026-11-28. Version: 1.0.0
"""
import json
import math

METHOD_ID = "attributed_energy_v4"
METHOD_NO_READINGS = "attributed_energy_capture_run_share"   # no per interval readings
MODEL_VERSION = "v4"


def reading_interval(timestamp_ns, interval_ns):
    """Interval of an EnergyCollector row: the tick ends at timestamp_ns."""
    return timestamp_ns - interval_ns, timestamp_ns


def _ov(a0, a1, b0, b1):
    """Overlap length of half open [a0, a1) and [b0, b1)."""
    return max(0, min(a1, b1) - max(a0, b0))


def contributions(readings, ticks, p_base_w, run_share):
    """
    readings: [(start_ns, end_ns, energy_uj)]; ticks: [(start_ns, end_ns, d_proc, d_busy)].
    Returns [(start_ns, end_ns, share or None, dynamic_uj, kind, energy_uj)];
    kind is measured, inferred or unknown.
    """
    out = []
    for s, e, uj in readings:
        n = e - s
        if n <= 0 or uj is None or uj < 0:
            continue                      # a negative counter delta is a wrap: unknown, never used
        wp = wb = 0.0
        bad = False
        for ts, te, dp, db in ticks:
            if te <= ts:
                continue
            o = _ov(s, e, ts, te)
            if o == 0:
                continue
            if dp is None or db is None or dp < 0 or db < 0:
                bad = True
                continue
            w = o / float(te - ts)
            wp += w * dp
            wb += w * db
        share, kind = None, "unknown"
        if not bad and wb > 0 and 0 <= wp <= wb:
            share, kind = wp / wb, "measured"
        elif run_share is not None:
            share, kind = float(run_share), "inferred"
        d = uj - p_base_w * n / 1e3               # W x ns / 1e3 = uJ
        out.append((s, e, share, d, kind, uj))
    return out


def window_energy(contribs, w0, w1):
    """
    A over [w0, w1). Returns dict with value (float, or None when any part of the
    window has no reading or no share), raw (package energy in the window), dynamic,
    inferred_ns, uncovered_ns, edge_readings (readings split at the window edges).
    A window of length 0 has value 0.
    """
    length = max(0, w1 - w0)
    value = raw = dyn = 0.0
    covered = inferred = edges = 0
    unknown = False
    for s, e, share, d, kind, uj in contribs:
        o = _ov(s, e, w0, w1)
        if o == 0:
            continue
        f = o / float(e - s)
        covered += o
        raw += f * uj
        dyn += f * d
        edges += o < (e - s)
        if kind == "unknown":
            unknown = True
            continue
        if kind == "inferred":
            inferred += o
        value += f * share * d
    uncovered = max(0, length - covered)
    if length > 0 and (unknown or uncovered > 0):
        value = None
    return {"value": value, "raw": raw, "dynamic": dyn, "inferred_ns": inferred,
            "uncovered_ns": uncovered, "edge_readings": edges, "length_ns": length}


def round_closed(parts):
    """
    Integer microjoules for parts that add up to the rounded whole exactly.
    The whole is rounded once (half up); each part is floored and the remaining
    microjoules go to the largest fractional remainders (ties by position).
    Returns (whole_int, [part_int]). Signed parts are handled the same way.
    """
    whole = int(math.floor(sum(parts) + 0.5))
    floors = [int(math.floor(p)) for p in parts]
    rem = whole - sum(floors)
    order = sorted(range(len(parts)), key=lambda i: (-(parts[i] - floors[i]), i))
    out = list(floors)
    for i in order[:rem]:
        out[i] += 1
    return whole, out


def _has_column(conn, table, col):
    return any(r[1] == col for r in conn.execute("PRAGMA table_info(%s)" % table))


def _has_table(conn, table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone() is not None


def load_readings(conn, run_id, package_domain_id):
    """Package readings of the run, each as (start_ns, end_ns, energy_uj)."""
    if package_domain_id is not None:
        rows = conn.execute(
            "SELECT esv.timestamp_ns, esv.interval_ns, esd.energy_uj FROM energy_sample_domains esd "
            "JOIN energy_samples_v2 esv ON esv.sample_id = esd.sample_id "
            "WHERE esd.run_id = ? AND esd.domain_id = ? ORDER BY esv.timestamp_ns",
            (run_id, package_domain_id)).fetchall()
        return [reading_interval(r[0], r[1]) + (r[2],) for r in rows if r[0] is not None and r[1]]
    rows = conn.execute(
        "SELECT sample_start_ns, sample_end_ns, pkg_end_uj - pkg_start_uj FROM energy_samples "
        "WHERE run_id = ? AND pkg_end_uj IS NOT NULL AND pkg_start_uj IS NOT NULL "
        "ORDER BY sample_start_ns", (run_id,)).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def load_ticks(conn, run_id):
    """Tick samples of the run, each as (start_ns, end_ns, d_proc, d_busy)."""
    if not _has_table(conn, "interrupt_samples"):
        return []
    nice = ("COALESCE(nice_ticks_end - nice_ticks_start, 0)"
            if _has_column(conn, "interrupt_samples", "nice_ticks_start") else "0")
    rows = conn.execute(
        "SELECT sample_start_ns, sample_end_ns, proc_ticks_end - proc_ticks_start, "
        "(user_ticks_end - user_ticks_start) + (system_ticks_end - system_ticks_start) + %s "
        "FROM interrupt_samples WHERE run_id = ? ORDER BY sample_start_ns" % nice,
        (run_id,)).fetchall()
    return [(r[0], r[1], r[2], r[3]) for r in rows]


def record_method(conn, run_id, value_uj, params, method_id, confidence):
    """Method record of runs.attributed_energy_uj (measurement_methodology), one row per run."""
    if not _has_table(conn, "measurement_methodology"):
        return
    p = json.dumps(params, sort_keys=True)
    cur = conn.execute(
        "UPDATE measurement_methodology SET method_id = ?, parameters_used = ?, value_raw = ?, "
        "confidence = ? WHERE run_id = ? AND metric_id = 'attributed_energy_uj'",
        (method_id, p, value_uj, confidence, run_id))
    if cur.rowcount == 0:
        conn.execute(
            "INSERT INTO measurement_methodology (run_id, metric_id, method_id, parameters_used, "
            "value_raw, value_unit, provenance, hw_available, confidence) "
            "VALUES (?, 'attributed_energy_uj', ?, ?, ?, 'µJ', 'CALCULATED', 1, ?)",
            (run_id, method_id, p, value_uj, confidence))
