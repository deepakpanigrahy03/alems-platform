"""
phase_attribution_etl.py — Phase Attribution ETL v2: Direct Sample Measurement.

METHODOLOGY CHANGE (v1 -> v2):
    v1: Weighted allocation — forces SUM(phases) = attributed by construction.
        Reviewer attack: "Your phase sums are normalized to attributed by design.
        This tells us nothing about whether phase boundaries captured real energy."

    v2: Direct sample measurement — each phase energy measured independently
        from hardware energy samples within phase timestamp windows.
        E_phase_i = raw_energy_i x cpu_frac_i  (direct, not normalized)
        inter_phase_energy_uj = attributed - SUM(E_phase_i)  (real residual)

        Reviewer defence: "Phase energies are independently measured from hardware
        samples. The inter-phase residual (Python overhead, tool dispatch,
        framework calls between phase boundaries) is explicitly captured and
        reported. No energy is hidden by normalization."

PLATFORM SUPPORT (PAC-4 compliant):
    x86 / UBUNTU2505 (RAPL):
        Source: energy_samples table (pkg_start_uj, pkg_end_uj, sample_start_ns)
        Method: _direct_phase_energy() — unchanged from original v2

    ARM / GN100 (SPBM):
        Source: energy_sample_domains JOIN energy_samples_v2 (via sample_id)
        Domain: domain_id=1 (PACKAGE) from energy_domains table
        Method: _direct_phase_energy_spbm() — added in P2-ETL-01
        Timestamps: energy_samples_v2.timestamp_ns used for phase windowing
        Energy: energy_sample_domains.energy_uj summed within window

    Platform is detected automatically via _get_cpu_package_domain_id().
    If energy_sample_domains has no PACKAGE domain rows, falls back to
    RAPL path — never raises, never silently corrupts. (Rule DC-3, PAC-4)

FORMULA (v2):
    raw_energy_i    = SUM(pkg_end_uj - pkg_start_uj) for samples in phase window
                      [x86] or SUM(energy_uj) for domain samples in window [ARM]
    cpu_frac_i      = (MAX(proc_ticks_end) - MIN(proc_ticks_start)) /
                      (MAX(total_ticks_end) - MIN(total_ticks_start))
    E_phase_i       = raw_energy_i x cpu_frac_i
    inter_phase_uj  = attributed - SUM(E_phase_i)
                      (positive = energy between phase boundaries)
                      (negative = measurement overlap — logged as warning)

PROVENANCE:
    E_phase_i          MEASURED   (direct from hardware samples x /proc ticks)
    inter_phase_energy CALCULATED (arithmetic residual)
    fallback path      INFERRED   (run-level cpu_fraction when phase ticks absent)

DATA SOURCES (x86):
    energy_samples       : pkg_start_uj, pkg_end_uj, sample_start_ns, sample_end_ns
    interrupt_samples    : proc_ticks_start/end, total_ticks_start/end
    orchestration_events : start_time_ns, end_time_ns per phase
    runs                 : attributed_energy_uj (run-level process share)

DATA SOURCES (ARM/GN100):
    energy_sample_domains : sample_id, domain_id, energy_uj
    energy_samples_v2     : sample_id, timestamp_ns, interval_ns
    interrupt_samples     : proc_ticks_start/end, total_ticks_start/end
    orchestration_events  : start_time_ns, end_time_ns per phase
    runs                  : attributed_energy_uj (run-level process share)

COMPATIBILITY:
    v1 runs: unaffected — v2 only runs for new runs and explicit backfill.
    orchestration_events: attribution_method column records 'sample_direct_v2'
    runs: phase_sample_coverage_pct column records measurement quality.
    x86 platforms: zero change to existing code path (PAC-4).

Run modes:
    Async per-run : process_run_async(run_id)         called from experiment_runner
    Manual        : python scripts/etl/phase_attribution_etl.py --run-id <id>
    Backfill      : python scripts/etl/phase_attribution_etl.py --backfill-all
"""

import argparse
import logging
import sqlite3
import threading
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

from core.storage.resolver import caller_store as get_alems_db_path
DB_PATH = get_alems_db_path()
PHASES  = ("planning", "execution", "synthesis")

# Method version — bump when formula changes
ATTRIBUTION_METHOD_V2       = "sample_direct_v2"
ATTRIBUTION_METHOD_FALLBACK = "fallback_run_level_v2"

# Domain name used to identify the CPU package channel on SPBM platforms.
# On GN100: domain_id=1, name='PACKAGE' confirmed 2026-06-28.
# Read from energy_domains at runtime — never hardcoded (Rule CQC-6).
_CPU_PACKAGE_DOMAIN_NAME = "PACKAGE"


def _conn(db_path, existing=None):
    if existing is not None:
        return existing
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _get_cpu_package_domain_id(conn):
    # type: (sqlite3.Connection) -> Optional[int]
    """
    Look up the CPU package domain_id from energy_domains table.

    Used to detect SPBM platform (ARM/GN100) vs RAPL platform (x86).
    Returns domain_id for the PACKAGE channel, or None if not present
    (indicating non-SPBM platform — not an error, triggers RAPL path).

    On GN100: returns 1 (PACKAGE domain, SPBM silicon accumulator).
    On UBUNTU2505: energy_domains may not have PACKAGE rows with data,
    returns None, x86 RAPL path is used unchanged.

    Rule CQC-6: domain name read from DB, never hardcoded as integer.
    """
    row = conn.execute(
        "SELECT domain_id FROM energy_domains WHERE name = ? LIMIT 1",
        (_CPU_PACKAGE_DOMAIN_NAME,)
    ).fetchone()
    if row is None:
        return None
    # Confirm this domain actually has rows in energy_sample_domains.
    # A domain_id existing in energy_domains but having zero sample rows
    # means this is not a SPBM platform — use RAPL path instead.
    count_row = conn.execute(
        "SELECT COUNT(*) as n FROM energy_sample_domains WHERE domain_id = ? LIMIT 1",
        (row[0],)
    ).fetchone()
    if not count_row or count_row["n"] == 0:
        return None
    return row[0]


def _get_phases(conn, run_id):
    # type: (sqlite3.Connection, int) -> list
    """
    Fetch all phase events for this run from orchestration_events.
    Returns list of rows with phase, start_time_ns, end_time_ns.
    """
    return conn.execute("""
        SELECT event_id, phase, start_time_ns, end_time_ns
        FROM orchestration_events
        WHERE run_id = ? AND phase IN ('planning','execution','synthesis')
        ORDER BY start_time_ns
    """, (run_id,)).fetchall()


def _direct_phase_energy(conn, run_id, start_ns, end_ns):
    # type: (sqlite3.Connection, int, int, int) -> Tuple[int, int]
    """
    Compute phase energy directly from RAPL energy_samples (x86 path).

    v2 method: SUM of per-interval deltas within phase window.
    Each sample stores pkg_end_uj - pkg_start_uj as the interval delta.
    Summing gives total package energy for that phase window.

    This is direct measurement — no allocation, no normalization.
    A sample is included if its measurement window falls within the phase window.

    Bug 14 fix: proportional bracketing for sub-sample phases.
    When no samples fall entirely inside the phase window (phase shorter than
    sample interval), find the bracketing sample that overlaps the window and
    allocate energy proportional to the overlap fraction.
    Provenance: energy value is MEASURED; time-slice fraction is CALCULATED.
    Accuracy bound: assumes flat power draw within the 100ms bracketing interval.

    Args:
        conn:     DB connection
        run_id:   run to query
        start_ns: phase start timestamp (ns)
        end_ns:   phase end timestamp (ns)

    Returns:
        (energy_uj, sample_count) — energy_uj=0 if no samples in window
    """
    row = conn.execute("""
        SELECT
            SUM(pkg_end_uj - pkg_start_uj) AS interval_sum,
            COUNT(*)                        AS n_samples
        FROM energy_samples
        WHERE run_id        = ?
          AND sample_start_ns >= ?
          AND sample_end_ns   <= ?
          AND pkg_end_uj IS NOT NULL
          AND pkg_start_uj IS NOT NULL
    """, (run_id, start_ns, end_ns)).fetchone()

    if row and row["interval_sum"] is not None and row["n_samples"] > 0:
        # At least one full sample inside the window — direct measurement path.
        energy = max(0, row["interval_sum"])
        return energy, row["n_samples"]

    # Bug 14 fix: no full samples inside window — find the bracketing interval.
    # The bracketing sample is the one whose window overlaps [start_ns, end_ns].
    # We take the sample with the largest overlap with the phase window.
    bracket = conn.execute("""
        SELECT
            pkg_start_uj,
            pkg_end_uj,
            sample_start_ns,
            sample_end_ns
        FROM energy_samples
        WHERE run_id        = ?
          AND sample_start_ns < ?
          AND sample_end_ns   > ?
          AND pkg_end_uj IS NOT NULL
          AND pkg_start_uj IS NOT NULL
        ORDER BY
            MIN(sample_end_ns, ?) - MAX(sample_start_ns, ?) DESC
        LIMIT 1
    """, (run_id, end_ns, start_ns, end_ns, start_ns)).fetchone()

    if not bracket:
        return 0, 0

    interval_ns   = bracket["sample_end_ns"] - bracket["sample_start_ns"]
    if interval_ns <= 0:
        return 0, 0

    # Overlap of phase window with bracketing sample interval.
    overlap_ns    = min(bracket["sample_end_ns"], end_ns) - max(bracket["sample_start_ns"], start_ns)
    overlap_frac  = overlap_ns / interval_ns

    interval_energy_uj = max(0, bracket["pkg_end_uj"] - bracket["pkg_start_uj"])
    # Proportional slice: phase gets its time-fraction of the interval energy.
    energy = int(interval_energy_uj * overlap_frac)

    logger.debug(
        "_direct_phase_energy: proportional bracket run=%d "
        "phase=[%d,%d] bracket=[%d,%d] overlap_frac=%.4f energy_uj=%d",
        run_id, start_ns, end_ns,
        bracket["sample_start_ns"], bracket["sample_end_ns"],
        overlap_frac, energy,
    )
    # Return sample_count=0 so caller quality score stays conservative (0.5).
    return energy, 0


def _direct_phase_energy_spbm(conn, run_id, start_ns, end_ns, cpu_domain_id):
    # type: (sqlite3.Connection, int, int, int, int) -> Tuple[int, int]
    """
    Compute phase energy from energy_sample_domains (ARM/SPBM path).

    Used on GN100 where energy is stored in energy_sample_domains keyed
    by domain_id, not in energy_samples (RAPL/x86 only).

    energy_sample_domains has no timestamp column. Timestamps come from
    energy_samples_v2, joined via sample_id (confirmed 2026-06-28).

    A sample is included if its timestamp_ns falls within [start_ns, end_ns].
    energy_uj is the SPBM silicon accumulator reading for that sample interval.

    Provenance: MEASURED (direct from SPBM silicon accumulator, domain PACKAGE).
    cpu_fraction is applied by the caller in compute_phase_attribution().

    Args:
        conn:          Open DB connection
        run_id:        runs.run_id
        start_ns:      Phase start timestamp (nanoseconds)
        end_ns:        Phase end timestamp (nanoseconds)
        cpu_domain_id: energy_domains.domain_id for CPU PACKAGE channel

    Returns:
        (energy_uj, sample_count) — energy_uj=0 if no samples in window
    """
    row = conn.execute("""
        SELECT
            COALESCE(SUM(esd.energy_uj), 0) AS interval_sum,
            COUNT(*)                          AS n_samples
        FROM energy_sample_domains esd
        JOIN energy_samples_v2 esv ON esv.sample_id = esd.sample_id
        WHERE esd.run_id    = ?
          AND esd.domain_id = ?
          AND esv.timestamp_ns >= ?
          AND esv.timestamp_ns <= ?
    """, (run_id, cpu_domain_id, start_ns, end_ns)).fetchone()

    if row and row["n_samples"] > 0:
        # At least one SPBM sample inside the window — direct measurement path.
        energy = max(0, int(row["interval_sum"]))
        return energy, row["n_samples"]

    # Bug 14 fix: no SPBM samples inside window — proportional bracketing.
    # energy_samples_v2.timestamp_ns is the sample midpoint (SPBM convention).
    # interval_ns gives the sample duration — used to reconstruct the window.
    # We find the sample whose window [t - interval/2, t + interval/2] overlaps
    # the phase window, then allocate its energy proportional to overlap fraction.
    bracket = conn.execute("""
        SELECT
            esd.energy_uj         AS sample_energy_uj,
            esv.timestamp_ns      AS ts,
            esv.interval_ns       AS interval_ns
        FROM energy_sample_domains esd
        JOIN energy_samples_v2 esv ON esv.sample_id = esd.sample_id
        WHERE esd.run_id    = ?
          AND esd.domain_id = ?
          AND esv.timestamp_ns - (esv.interval_ns / 2) < ?
          AND esv.timestamp_ns + (esv.interval_ns / 2) > ?
          AND esd.energy_uj IS NOT NULL
          AND esd.energy_uj > 0
        ORDER BY
            MIN(esv.timestamp_ns + (esv.interval_ns / 2), ?)
            - MAX(esv.timestamp_ns - (esv.interval_ns / 2), ?) DESC
        LIMIT 1
    """, (run_id, cpu_domain_id, end_ns, start_ns, end_ns, start_ns)).fetchone()

    if not bracket or not bracket["interval_ns"]:
        return 0, 0

    half_ns      = bracket["interval_ns"] // 2
    sample_start = bracket["ts"] - half_ns
    sample_end   = bracket["ts"] + half_ns
    interval_ns  = sample_end - sample_start
    if interval_ns <= 0:
        return 0, 0

    overlap_ns   = min(sample_end, end_ns) - max(sample_start, start_ns)
    overlap_frac = overlap_ns / interval_ns

    energy = int(max(0, bracket["sample_energy_uj"]) * overlap_frac)

    logger.debug(
        "_direct_phase_energy_spbm: proportional bracket run=%d "
        "phase=[%d,%d] sample_ts=%d interval_ns=%d overlap_frac=%.4f energy_uj=%d",
        run_id, start_ns, end_ns,
        bracket["ts"], bracket["interval_ns"],
        overlap_frac, energy,
    )
    # Return sample_count=0 so caller quality score stays conservative (0.5).
    return energy, 0

def _phase_cpu_fraction(conn, run_id, start_ns, end_ns):
    # type: (sqlite3.Connection, int, int, int) -> Tuple[Optional[float], int, int, int]
    """
    Counter delta method for process CPU fraction within phase window.

    Uses MAX-MIN on proc_ticks and total_ticks within phase timestamp bounds.
    Returns (cpu_fraction, proc_delta, total_delta, n_samples).
    cpu_fraction is None when insufficient interrupt_samples data.
    """
    row = conn.execute("""
        SELECT
            MIN(proc_ticks_start)  AS proc_min,
            MAX(proc_ticks_end)    AS proc_max,
            MIN(total_ticks_start) AS total_min,
            MAX(total_ticks_end)   AS total_max,
            COUNT(*)               AS n_samples
        FROM interrupt_samples
        WHERE run_id        = ?
          AND sample_start_ns >= ?
          AND sample_end_ns   <= ?
    """, (run_id, start_ns, end_ns)).fetchone()

    if not row or row["proc_min"] is None or row["total_min"] is None:
        return None, 0, 0, row["n_samples"] if row else 0

    proc_delta  = row["proc_max"]  - row["proc_min"]
    total_delta = row["total_max"] - row["total_min"]

    if total_delta <= 0:
        return None, proc_delta, total_delta, row["n_samples"]

    frac = max(0.0, min(1.0, proc_delta / total_delta))
    return frac, proc_delta, total_delta, row["n_samples"]


def _fallback_cpu_fraction(conn, run_id):
    # type: (sqlite3.Connection, int) -> float
    """
    Run-level cpu_fraction fallback when phase-level ticks unavailable.
    Provenance: INFERRED (run-level proxy for phase-level measurement).
    """
    row = conn.execute(
        "SELECT cpu_fraction FROM runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if not row or row["cpu_fraction"] is None:
        return 0.0
    return float(row["cpu_fraction"])


def _total_run_samples(conn, run_id, use_spbm, cpu_domain_id):
    # type: (sqlite3.Connection, int, bool, Optional[int]) -> int
    """
    Total energy sample rows for this run — used for coverage computation.

    Uses energy_sample_domains for SPBM platforms, energy_samples for RAPL.
    Coverage denominator must match the source used for phase measurement.
    """
    if use_spbm and cpu_domain_id is not None:
        # Count SPBM PACKAGE domain samples for this run
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM energy_sample_domains "
            "WHERE run_id = ? AND domain_id = ?",
            (run_id, cpu_domain_id)
        ).fetchone()
    else:
        # Count RAPL energy_samples for this run
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM energy_samples WHERE run_id = ?",
            (run_id,)
        ).fetchone()
    return row["n"] if row else 0


ATTRIBUTION_METHOD_V3       = "sample_direct_v3"
ATTRIBUTION_METHOD_V3_FALLBACK = "run_share_v3"


def _has_column(conn, table, column):
    # type: (sqlite3.Connection, str, str) -> bool
    return any(r[1] == column for r in conn.execute("PRAGMA table_info(%s)" % table))


def busy_share(conn, run_id, start_ns, end_ns):
    # type: (sqlite3.Connection, int, int, int) -> Tuple[Optional[float], Optional[str], int]
    """
    Process share of user+nice+system ticks inside [start_ns, end_ns] (v3).

    Same denominator as runs.cpu_fraction (read_total_cpu_ticks). Sums per
    sample deltas, so idle ticks never enter. Rows without nice ticks
    (before v129) use user+system and say so in the returned basis.

    Returns (share or None, basis 'user_nice_system' | 'user_system' | None, n_samples).
    share is None when process ticks are unknown or the denominator is not positive.
    """
    nice = ("COALESCE(nice_ticks_end - nice_ticks_start, 0)"
            if _has_column(conn, "interrupt_samples", "nice_ticks_start") else "0")
    row = conn.execute("""
        SELECT SUM(proc_ticks_end - proc_ticks_start)                         AS d_proc,
               COUNT(proc_ticks_start)                                        AS n_proc,
               SUM((user_ticks_end - user_ticks_start)
                   + (system_ticks_end - system_ticks_start) + %s)            AS d_busy,
               SUM(CASE WHEN %s THEN 1 ELSE 0 END)                            AS n_nice,
               COUNT(*)                                                       AS n
        FROM interrupt_samples
        WHERE run_id = ? AND sample_start_ns >= ? AND sample_end_ns <= ?
    """ % (nice, "nice_ticks_start IS NOT NULL"
           if _has_column(conn, "interrupt_samples", "nice_ticks_start") else "0"),
        (run_id, start_ns, end_ns)).fetchone()
    n = row["n"] or 0
    if n == 0 or not row["n_proc"] or row["n_proc"] < n or row["d_proc"] is None:
        return None, None, n
    if row["d_busy"] is None or row["d_busy"] <= 0 or row["d_proc"] < 0:
        return None, None, n
    basis = "user_nice_system" if row["n_nice"] == n else "user_system"
    return max(0.0, min(1.0, row["d_proc"] / float(row["d_busy"]))), basis, n


def _task_window(run):
    # type: (sqlite3.Row) -> Optional[Tuple[int, int]]
    """[t0, t1] from the run row (same rule as run_persistence._insert_task_events)."""
    if run["start_time_ns"] is None or run["pre_task_duration_ns"] is None \
            or run["task_duration_ns"] is None:
        return None
    t0 = run["start_time_ns"] + run["pre_task_duration_ns"]
    return t0, t0 + run["task_duration_ns"]


def _gaps(window, intervals):
    # type: (Tuple[int, int], list) -> list
    """Complement of the union of intervals inside window (nested work counted once)."""
    lo, hi = window
    merged = []
    for s, e in sorted((max(lo, s), min(hi, e)) for s, e in intervals):
        if e <= s:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    out, cur = [], lo
    for s, e in merged:
        if s > cur:
            out.append((cur, s))
        cur = max(cur, e)
    if cur < hi:
        out.append((cur, hi))
    return out


def _covered_ns(conn, run_id, start_ns, end_ns, use_spbm, cpu_domain_id):
    # type: (sqlite3.Connection, int, int, int, bool, Optional[int]) -> int
    """Sum of sample intervals counted inside the window (same filter as the raw energy)."""
    if use_spbm:
        row = conn.execute("""
            SELECT COALESCE(SUM(esv.interval_ns), 0) FROM energy_sample_domains esd
            JOIN energy_samples_v2 esv ON esv.sample_id = esd.sample_id
            WHERE esd.run_id = ? AND esd.domain_id = ?
              AND esv.timestamp_ns >= ? AND esv.timestamp_ns <= ?
        """, (run_id, cpu_domain_id, start_ns, end_ns)).fetchone()
    else:
        row = conn.execute("""
            SELECT COALESCE(SUM(sample_end_ns - sample_start_ns), 0) FROM energy_samples
            WHERE run_id = ? AND sample_start_ns >= ? AND sample_end_ns <= ?
              AND pkg_end_uj IS NOT NULL AND pkg_start_uj IS NOT NULL
        """, (run_id, start_ns, end_ns)).fetchone()
    return int(row[0] or 0)


def _window_estimate(conn, run_id, start_ns, end_ns, use_spbm, cpu_domain_id,
                     p_base_w, run_share):
    # type: (...) -> dict
    """
    Local attributed estimate for one window: share x (raw - P_baseline x duration).
    Fallback to the run share (INFERRED) when the window has no tick data.
    energy None when unknown (MIC-1).
    """
    if use_spbm:
        raw, n_e = _direct_phase_energy_spbm(conn, run_id, start_ns, end_ns, cpu_domain_id)
    else:
        raw, n_e = _direct_phase_energy(conn, run_id, start_ns, end_ns)
    share, basis, n_t = busy_share(conn, run_id, start_ns, end_ns)
    if share is not None:
        method, quality = ATTRIBUTION_METHOD_V3, (min(1.0, n_e / 10.0) if n_e > 0 else 0.5)
    elif run_share is not None:
        share, basis, method, quality = run_share, "run_cpu_fraction", ATTRIBUTION_METHOD_V3_FALLBACK, 0.3
    else:
        method, quality = None, None
    # Baseline only over the time the energy samples cover: a window part
    # without samples is unknown, never negative energy (it stays in the residual).
    covered_ns = _covered_ns(conn, run_id, start_ns, end_ns, use_spbm, cpu_domain_id) \
        if n_e > 0 else (end_ns - start_ns if raw else 0)
    dynamic = None
    if raw is not None and p_base_w is not None:
        dynamic = raw - p_base_w * covered_ns / 1e3   # W x ns / 1e3 = uJ
    energy = int(round(share * dynamic)) if share is not None and dynamic is not None else None
    return {"raw": raw, "dynamic": dynamic, "share": share, "basis": basis,
            "energy": energy, "method": method, "quality": quality, "n_energy": n_e,
            "uncovered_ns": max(0, (end_ns - start_ns) - covered_ns)}


def _top_level_ids(phases):
    # type: (list) -> set
    """Event ids not inside a longer event's window (a tool_call inside its execution).
    Phase totals and coverage use these only, so nested time and energy count once."""
    ids = set()
    for p in phases:
        p_len = p["end_time_ns"] - p["start_time_ns"]
        inside = any(q["event_id"] != p["event_id"]
                     and q["start_time_ns"] <= p["start_time_ns"]
                     and p["end_time_ns"] <= q["end_time_ns"]
                     and (q["end_time_ns"] - q["start_time_ns"]) > p_len
                     for q in phases)
        if not inside:
            ids.add(p["event_id"])
    return ids


# Marks events derived from LLM calls (linear runs record none of their own): provenance, never mixed with recorded ones
LINEAR_EVENT_SOURCE = "linear_from_llm_interactions_v1"


def _derive_linear_events(conn, run_id):
    # type: (sqlite3.Connection, int) -> int
    """
    Linear runs record no orchestration events, so they had no phases (laws R3, R4,
    T1 could not check them). Derive one 'execution' event per recorded LLM call,
    from request start to last token; the time between calls is the gap (local
    work: prompt building, response handling). Idempotent: a run that already has
    events is left alone. Returns the number of events written.
    """
    if conn.execute("SELECT 1 FROM orchestration_events WHERE run_id = ? LIMIT 1", (run_id,)).fetchone():
        return 0
    calls = conn.execute(
        "SELECT step_index, request_start_ns, last_token_time_ns FROM llm_interactions WHERE run_id = ? "
        "AND request_start_ns IS NOT NULL AND last_token_time_ns > request_start_ns ORDER BY request_start_ns",
        (run_id,)).fetchall()
    for step, start, end in calls:
        conn.execute(
            "INSERT INTO orchestration_events (run_id, step_index, phase, event_type, start_time_ns, end_time_ns, "
            "duration_ns, agent_id) VALUES (?, ?, 'execution', 'execution', ?, ?, ?, ?)",
            (run_id, step or 0, start, end, end - start, LINEAR_EVENT_SOURCE))
    if calls:
        # T1 reads the phase times: a linear run plans and synthesises nothing, it executes its calls
        conn.execute(
            "UPDATE runs SET planning_time_ms = COALESCE(planning_time_ms, 0), synthesis_time_ms = COALESCE(synthesis_time_ms, 0), "
            "execution_time_ms = COALESCE(execution_time_ms, ?) WHERE run_id = ?",
            (sum(e - s for _, s, e in calls) / 1e6, run_id))
    return len(calls)


def compute_phase_attribution(run_id, db_path=DB_PATH, conn=None):
    # type: (int, str, object) -> dict
    """
    Attribution v4 (docs research/attribution-model-contract.md).

    One rule for the task window [t0, t1), every orchestration event and every gap:
    A(W) = sum over package readings of (time fraction of the reading inside W) x
    (process share of busy ticks in the reading) x (reading energy minus baseline
    power x reading length). Top level events, clipped so they do not overlap, and
    the gaps between them partition the task, so their stored integers add up to
    runs.attributed_energy_uj exactly (round_closed). Writes in one commit: the run
    value, phase and gap energies, per event energies, the attempt energy of this run
    and the method record. Unknown is NULL, never 0. Runs without events (linear)
    get the run value only.
    """
    _own_conn = conn is None
    conn = _conn(db_path, existing=conn)
    _prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row   # restored before return (shared writer connection)
    try:
        _derive_linear_events(conn, run_id)    # linear runs: one execution event per LLM call
        return _compute_v4(conn, run_id, _own_conn)
    finally:
        if not _own_conn:
            conn.row_factory = _prev_factory


def _compute_v4(conn, run_id, _own_conn):
    # type: (sqlite3.Connection, int, bool) -> dict
    """Body of compute_phase_attribution (v4)."""
    from core.attribution import attributed_energy as AE

    def _done(result):
        conn.commit()
        if _own_conn:
            conn.close()
        return result

    run = conn.execute(
        "SELECT attributed_energy_uj, baseline_energy_uj, duration_ns, cpu_fraction, "
        "start_time_ns, pre_task_duration_ns, task_duration_ns FROM runs WHERE run_id = ?",
        (run_id,)).fetchone()
    if not run:
        return _done({"error": "run %d not found" % run_id})
    window = _task_window(run)
    if window is None or run["baseline_energy_uj"] is None or not run["duration_ns"]:
        return _done({"error": "run %d: task window or baseline unknown" % run_id})
    t0, t1 = window
    # Split base: the CPU meters with their own idle (mean - 2 sigma each). A machine
    # without a CPU meter splits the package with the run baseline, as before.
    cpu = AE.load_cpu_readings(conn, run_id)
    if cpu is not None:
        readings, p_base_w, split_base = cpu
    else:
        p_base_w = run["baseline_energy_uj"] / run["duration_ns"] * 1e3
        readings = AE.load_readings(conn, run_id, _get_cpu_package_domain_id(conn))
        split_base = "package"
    if not readings:
        AE.record_method(conn, run_id, run["attributed_energy_uj"],
                         {"model": AE.MODEL_VERSION, "reason": "no package readings"},
                         AE.METHOD_NO_READINGS, None)
        return _done({"error": "run %d: no package readings; capture value kept" % run_id})
    contribs = AE.contributions(readings, AE.load_ticks(conn, run_id), p_base_w, run["cpu_fraction"])

    phases = _get_phases(conn, run_id) or []
    top_ids = _top_level_ids(phases) if phases else set()
    top = sorted((p for p in phases if p["event_id"] in top_ids),
                 key=lambda p: (p["start_time_ns"], p["event_id"]))
    # Exclusive pieces of the top level events inside the task (an overlap goes to the earlier event).
    children, cur = [], t0
    for p in top:
        s = max(p["start_time_ns"], cur)
        e = min(p["end_time_ns"], t1)
        e = max(e, s)
        children.append(("event", p, s, e))
        cur = max(cur, e)
    for s, e in _gaps(window, [(p["start_time_ns"], p["end_time_ns"]) for p in top]):
        children.append(("gap", None, s, e))
    children.sort(key=lambda c: (c[2], c[3]))

    task = AE.window_energy(contribs, t0, t1)
    est = [AE.window_energy(contribs, s, e) for _, _, s, e in children]
    known = task["value"] is not None and all(x["value"] is not None for x in est)
    if known:
        run_uj, ints = AE.round_closed([x["value"] for x in est] or [task["value"]])
        if not est:
            ints = []
    else:
        run_uj, ints = None, [None] * len(est)

    totals = {ph: (0 if known else None) for ph in PHASES}
    inter = 0 if known else None
    events_ns = 0
    for (kind, p, s, e), x, v in zip(children, est, ints):
        if kind == "gap":
            if known:
                inter += v
            continue
        events_ns += e - s
        if p["phase"] in totals and known:
            totals[p["phase"]] += v
        elif p["phase"] not in totals:
            logger.error("phase_attribution v4: run=%d event %s has phase %r outside %s",
                         run_id, p["event_id"], p["phase"], PHASES)
        _write_event(conn, p["event_id"], x, v, AE)
    # Nested events: their own window, an inclusive view of the enclosing event.
    for p in phases:
        if p["event_id"] in top_ids:
            continue
        s = max(p["start_time_ns"], t0)
        x = AE.window_energy(contribs, s, max(min(p["end_time_ns"], t1), s))
        v = None if x["value"] is None else AE.round_closed([x["value"]])[0]
        _write_event(conn, p["event_id"], x, v, AE)

    conn.execute("UPDATE runs SET attributed_energy_uj = ? WHERE run_id = ?", (run_uj, run_id))
    if phases:
        conn.execute("""
            UPDATE runs SET planning_energy_uj = ?, execution_energy_uj = ?,
                   synthesis_energy_uj = ?, inter_phase_energy_uj = ?
            WHERE run_id = ?
        """, (totals.get("planning"), totals.get("execution"), totals.get("synthesis"),
              inter, run_id))
        if _has_column(conn, "runs", "phase_sample_coverage_pct"):
            conn.execute("UPDATE runs SET phase_sample_coverage_pct = ? WHERE run_id = ?",
                         (round(100.0 * events_ns / (t1 - t0), 2) if t1 > t0 else None, run_id))
    # The attempt's energy is its run's attributed energy (same value, same commit).
    if AE._has_table(conn, "goal_attempt"):
        conn.execute("UPDATE goal_attempt SET energy_uj = ? WHERE run_id = ?", (run_uj, run_id))
    task_ns = max(1, t1 - t0)
    # Host interrupt share of the split base (irq + softirq / busy), same rule, no fallback share.
    irq = AE.window_energy(AE.contributions(readings, AE.load_ticks(conn, run_id, "irq"),
                                            p_base_w, None), t0, t1)
    params = {"model": AE.MODEL_VERSION, "task_ns": task_ns, "split_base": split_base,
              "split_idle_w": p_base_w, "split_dynamic_uj": int(round(task["dynamic"])),
              "busy_ticks": AE.busy_ticks_label(conn, run_id),
              "interrupt_uj": None if irq["value"] is None else int(round(irq["value"])),
              "reading_interval": "timestamp is the tick end",
              "readings_in_task": sum(1 for c in contribs if c[1] > t0 and c[0] < t1),
              "edge_readings_split": task["edge_readings"],
              "share_inferred_ns": task["inferred_ns"], "unmeasured_ns": task["uncovered_ns"],
              "run_share_capture": run["cpu_fraction"], "value_before_v4_uj": run["attributed_energy_uj"]}
    confidence = None if run_uj is None else round(
        (1.0 - task["uncovered_ns"] / float(task_ns)) * (1.0 - task["inferred_ns"] / float(task_ns)), 4)
    AE.record_method(conn, run_id, run_uj, params, AE.METHOD_ID, confidence)
    return _done({"planning": totals.get("planning"), "execution": totals.get("execution"),
                  "synthesis": totals.get("synthesis"), "inter_phase_uj": inter,
                  "attributed": run_uj, "known": known, "share_inferred_ns": task["inferred_ns"],
                  "unmeasured_ns": task["uncovered_ns"], "events": len(top),
                  "residual_uj": None if run_uj is None or not phases else
                  run_uj - (sum(v for v in totals.values() if v is not None) + inter)})


def _write_event(conn, event_id, x, value_uj, AE):
    """Per event energy of one orchestration event (v4)."""
    share = (value_uj / x["dynamic"]) if (value_uj is not None and x["dynamic"]) else None
    quality = (round(1.0 - x["inferred_ns"] / float(x["length_ns"]), 4)
               if x["length_ns"] and value_uj is not None else None)
    conn.execute("""
        UPDATE orchestration_events
        SET raw_energy_uj = ?, cpu_fraction_per_phase = ?, attributed_energy_uj = ?,
            attribution_method = ?, quality_score = ?
        WHERE event_id = ?
    """, (int(round(x["raw"])), share, value_uj, AE.METHOD_ID, quality, event_id))


def phase_residual(conn, run_id):
    # type: (sqlite3.Connection, int) -> Optional[int]
    """Signed residual from the stored run row (used by the attribution ETL)."""
    r = conn.execute("SELECT attributed_energy_uj, planning_energy_uj, execution_energy_uj, "
                     "synthesis_energy_uj, inter_phase_energy_uj FROM runs WHERE run_id = ?",
                     (run_id,)).fetchone()
    if r is None or any(v is None for v in r):
        return None
    return r[0] - (r[1] + r[2] + r[3] + r[4])


def process_run_async(run_id, db_path=DB_PATH):
    # type: (int, str) -> None
    """
    Non-blocking background thread — called from experiment_runner after save_pair.
    Also called from run_experiment.py after execute_goal completes.
    """
    t = threading.Thread(
        target=compute_phase_attribution,
        args=(run_id, db_path),
        daemon=True,
    )
    t.start()


def backfill_all(db_path=DB_PATH):
    # type: (str) -> None
    """
    Backfill all agentic runs with v2 phase attribution.
    Safe to rerun — idempotent (UPDATE not INSERT).
    Works on both x86 (RAPL) and ARM (SPBM) databases.
    Platform is detected automatically per run.
    """
    conn = _conn(db_path)
    runs = conn.execute(
        "SELECT run_id FROM runs WHERE workflow_type='agentic' ORDER BY run_id"
    ).fetchall()
    conn.close()

    print("Backfilling %d agentic runs with phase_attribution v2..." % len(runs))
    ok = err = 0
    for row in runs:
        result = compute_phase_attribution(row["run_id"], db_path)
        if "error" in result:
            print("  run %d: SKIP — %s" % (row["run_id"], result["error"]))
            err += 1
        else:
            print(
                "  run %d: plan=%s exec=%s synth=%s inter=%s residual=%s" % (
                    row["run_id"], result["planning"], result["execution"],
                    result["synthesis"], result["inter_phase_uj"], result["residual_uj"],
                )
            )
            ok += 1

    print("Done: %d ok, %d skipped." % (ok, err))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Phase attribution ETL v2 — direct sample measurement"
    )
    parser.add_argument("--run-id",       type=int, help="Process single run")
    parser.add_argument("--backfill-all", action="store_true",
                        help="Reprocess all agentic runs")
    parser.add_argument("--db",           default=DB_PATH)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    if args.backfill_all:
        backfill_all(args.db)
    elif args.run_id:
        result = compute_phase_attribution(args.run_id, args.db)
        print(result)
    else:
        parser.print_help()
