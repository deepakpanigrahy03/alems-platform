"""
core/attribution/task_energy.py: task energy by the A-LEMS standard (method task_energy_v1).

A task's energy is everything the machine does because the task ran, at fixed boundaries, over the task
window [t0, t1) (docs: research/task-energy-standard.md):
    SoC  = package gross (runs.pkg_energy_uj); marginal = package dynamic (runs.dynamic_energy_uj)
    wall = the wall meter (config/energy_standard.yaml, GB10: DC_INPUT) summed over its readings in the task
           window; idle = max(0, mean - 2 sigma) of the run's baseline x window; dynamic = gross - idle
Attempts carry their run's task energy; a goal sums its distinct runs, with the winning attempt as
successful energy and the rest as overhead. Unknown stays NULL (MIC-1). Every function is idempotent.

Author: Deepak Panigrahy
Date: 2026-11-30
Version: 1.0.1
"""
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

METHOD_ID = "task_energy_v1"
# The standard's boundaries live in config, so a platform change never touches this code (CQC-6).
CONFIG = Path(__file__).resolve().parents[2] / "config" / "energy_standard.yaml"


def _has(conn, table, col=None):
    """True when the table (and, if given, the column) exists: older stores lack the v138 fields."""
    found = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if not found:
        return False
    # PRAGMA rows are (cid, name, type, ...): column name is field 1
    return col is None or any(r[1] == col for r in conn.execute("PRAGMA table_info(%s)" % table))


def wall_names(path=None):
    """Wall meter names from the standard config, in order of preference; [] when the config is absent."""
    import yaml
    p = Path(path) if path else CONFIG
    if not p.is_file():
        return []
    doc = yaml.safe_load(p.read_text()) or {}
    return list((doc.get("boundaries") or {}).get("wall") or [])


def _task_window(conn, run_id):
    """(t0, t1) wall stamps of the run's task marks, or None when either mark is missing."""
    # Every meter is read at the same instant per mark, so one stamp per mark is enough.
    marks = dict(conn.execute("SELECT mark, MAX(mark_wall_ns) FROM run_boundary_reads WHERE run_id = ? GROUP BY mark",
                              (run_id,)).fetchall())
    if marks.get("t0") is None or marks.get("t1") is None:
        return None
    return marks["t0"], marks["t1"]


def _domain_id(conn, name):
    """energy_domains id of a meter name, or None when this store's catalog lacks it."""
    row = conn.execute("SELECT domain_id FROM energy_domains WHERE name = ?", (name,)).fetchone()
    return row[0] if row else None


def _wall_gross(conn, run_id, dom, window):
    """Sum of the wall meter's readings that end inside (t0, t1]; None when the run has no such reading."""
    # A reading's timestamp marks the END of its interval, so readings ending after t0 and at or before t1
    # belong to the task. Edge readings that straddle a mark are the known error (laws use 2 intervals).
    total, count = conn.execute(
        "SELECT SUM(d.energy_uj), COUNT(*) FROM energy_samples_v2 s "
        "JOIN energy_sample_domains d ON d.sample_id = s.sample_id "
        "WHERE s.run_id = ? AND d.domain_id = ? AND s.timestamp_ns > ? AND s.timestamp_ns <= ?",
        (run_id, dom, window[0], window[1])).fetchone()
    return total if count else None


def _wall_idle(conn, run_id, dom, window):
    """Idle energy of the wall meter over the window from the run's own baseline; None when not measured."""
    row = conn.execute("SELECT b.power_watts, b.std_watts FROM idle_baseline_domains b "
                       "JOIN runs r ON r.baseline_id = b.baseline_id WHERE r.run_id = ? AND b.domain_id = ?",
                       (run_id, dom)).fetchone()
    if not row or row[0] is None or row[1] is None:
        return None
    # mean - 2 sigma, never negative: the same deliberately low idle as every other meter (W x ns / 1e3 = uJ)
    return max(0.0, row[0] - 2.0 * row[1]) * (window[1] - window[0]) / 1e3


def _wall_values(conn, run_id, names):
    """(gross, idle, meter name) of the first configured wall meter with readings in the task window."""
    window = _task_window(conn, run_id)
    if window is None:
        return None, None, None
    for name in names:
        dom = _domain_id(conn, name)
        gross = _wall_gross(conn, run_id, dom, window) if dom is not None else None
        if gross is not None:
            return gross, _wall_idle(conn, run_id, dom, window), name
    return None, None, None


def compute_wall(run_id, conn, names=None):
    """Write runs.wall_energy_uj, wall_idle_uj, wall_dynamic_uj, wall_method for the task window; returns gross."""
    if not _has(conn, "runs", "wall_energy_uj") or not _has(conn, "run_boundary_reads"):
        return None                               # store before v138: nothing to write, not an error
    gross, idle, used = _wall_values(conn, run_id, wall_names() if names is None else names)
    dyn = gross - idle if gross is not None and idle is not None else None
    as_int = lambda x: None if x is None else int(round(x))
    conn.execute("UPDATE runs SET wall_energy_uj = ?, wall_idle_uj = ?, wall_dynamic_uj = ?, wall_method = ? "
                 "WHERE run_id = ?", (as_int(gross), as_int(idle), as_int(dyn),
                                      ("%s:%s" % (METHOD_ID, used)) if used else None, run_id))
    return gross


def _sum(values):
    """Sum, or None when any value is unknown: an unknown part makes the total unknown (MIC-1)."""
    vals = list(values)
    return None if not vals or any(v is None for v in vals) else sum(vals)


def _copy_to_attempts(conn, goal_id):
    """Each attempt of the goal takes its run's task energy (final values, after attribution and parts)."""
    conn.execute(
        """UPDATE goal_attempt SET
             task_energy_uj  = (SELECT r.pkg_energy_uj     FROM runs r WHERE r.run_id = goal_attempt.run_id),
             task_dynamic_uj = (SELECT r.dynamic_energy_uj FROM runs r WHERE r.run_id = goal_attempt.run_id),
             wall_energy_uj  = (SELECT r.wall_energy_uj    FROM runs r WHERE r.run_id = goal_attempt.run_id),
             wall_dynamic_uj = (SELECT r.wall_dynamic_uj   FROM runs r WHERE r.run_id = goal_attempt.run_id)
           WHERE goal_id = ? AND run_id > 0 AND EXISTS (SELECT 1 FROM runs r WHERE r.run_id = goal_attempt.run_id)""",
        (goal_id,))


def _successful_and_overhead(rows, total):
    """(successful, overhead) of a goal: the one winner, 0 when none won, unknown when several claim it."""
    winners = [r for r in rows if r[1]]
    if len(winners) == 1:
        succ = winners[0][2]
    elif not winners and total is not None:
        succ = 0                                  # no attempt succeeded: the whole goal is overhead
    else:
        succ = None                               # two winners is an inconsistent goal: leave it unknown
    over = total - succ if total is not None and succ is not None else None
    return succ, over


def refresh_goal(goal_id, conn):
    """Attempts take their run's task energy; the goal sums its distinct runs. Returns the number of runs."""
    if not _has(conn, "goal_attempt", "task_energy_uj") or not _has(conn, "goal_execution", "task_energy_uj"):
        return 0                                  # store before v138
    _copy_to_attempts(conn, goal_id)
    # One row per distinct run: a run shared by two attempt rows is counted once.
    rows = conn.execute(
        "SELECT run_id, MAX(is_winning), MAX(task_energy_uj), MAX(task_dynamic_uj), MAX(wall_energy_uj), "
        "MAX(wall_dynamic_uj) FROM goal_attempt WHERE goal_id = ? AND run_id > 0 GROUP BY run_id", (goal_id,)).fetchall()
    if not rows:
        return 0
    total = _sum(r[2] for r in rows)
    succ, over = _successful_and_overhead(rows, total)
    conn.execute("UPDATE goal_execution SET task_energy_uj = ?, task_dynamic_uj = ?, task_energy_successful_uj = ?, "
                 "task_energy_overhead_uj = ?, wall_energy_uj = ?, wall_dynamic_uj = ? WHERE goal_id = ?",
                 (total, _sum(r[3] for r in rows), succ, over, _sum(r[4] for r in rows), _sum(r[5] for r in rows), goal_id))
    return len(rows)
