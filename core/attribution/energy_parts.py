"""
Energy of a run per part (package, cpu, gpu, memory, other, rest of SoC) and window (pre, task, post).

Method energy_parts_v1. Every number comes from two counter reads and the run's own idle baseline:
    gross(part, W)   = sum over the part's meters m of read_m(W end) - read_m(W start)
    idle(part, W)    = sum over m of max(0, mean_m - 2 sigma_m) x |W|
    dynamic(part, W) = gross - idle (signed, never clamped)
    soc_rest         = package - every measured part, for gross, idle and dynamic alike
The package is the read meter with no parent and no role; parts are its children with role cpu,
gpu, memory or other (energy_domains.split_role). 'view' meters measure energy another meter
already measures and are never summed. A part without a meter on this machine has no row: its
energy stays in soc_rest. Unknown stays NULL, never 0.

Windows: pre = [before, t0), task = [t0, t1), post = [t1, after), from the mark wall stamps.

Author: Deepak Panigrahy. Date: 2026-11-29. Version: 1.0.0
"""
import logging

logger = logging.getLogger(__name__)

METHOD_ID = "energy_parts_v1"
WINDOWS = (("pre", "before", "t0"), ("task", "t0", "t1"), ("post", "t1", "after"))
PART_ROLES = ("cpu", "gpu", "memory", "other")


def _has(conn, table, col=None):
    """True when the table (and, if given, the column) exists in this store."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone():
        return False
    return col is None or any(r[1] == col for r in conn.execute("PRAGMA table_info(%s)" % table))


def _meters(conn, run_id):
    """{domain_id: (name, parent_id, role)} for every meter read at the run's marks."""
    role = "d.split_role" if _has(conn, "energy_domains", "split_role") else "NULL"
    rows = conn.execute(
        "SELECT DISTINCT d.domain_id, d.name, d.parent_domain_id, %s FROM run_boundary_reads b "
        "JOIN energy_domains d ON d.domain_id = b.domain_id "
        "WHERE b.run_id = ? AND b.source = 'energy_reader'" % role, (run_id,)).fetchall()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def _reads(conn, run_id):
    """({(mark, domain_id): value_uj}, {mark: wall_ns}) from the run's boundary reads."""
    vals, wall = {}, {}
    for mark, dom, v, w in conn.execute(
            "SELECT mark, domain_id, value_uj, mark_wall_ns FROM run_boundary_reads "
            "WHERE run_id = ? AND source = 'energy_reader' AND domain_id IS NOT NULL", (run_id,)):
        vals[(mark, dom)] = v
        if w is not None:
            wall[mark] = w          # one stamp per mark: every meter is read at that instant
    return vals, wall


def _idle_w(conn, run_id, dom):
    """max(0, mean - 2 sigma) idle power of one meter from the run's own baseline; None if missing."""
    if not _has(conn, "idle_baseline_domains"):
        return None
    r = conn.execute("SELECT b.power_watts, b.std_watts FROM idle_baseline_domains b "
                     "JOIN runs r ON r.baseline_id = b.baseline_id "
                     "WHERE r.run_id = ? AND b.domain_id = ?", (run_id, dom)).fetchone()
    if r is None or r[0] is None or r[1] is None:
        return None
    return max(0.0, r[0] - 2.0 * r[1])


def _part(conn, run_id, doms, vals, start, end, window_ns):
    """(gross, idle, dynamic) of a set of meters over one window; gross None if a read is missing."""
    gross = idle = 0.0
    for d in doms:
        a, b = vals.get((start, d)), vals.get((end, d))
        if a is None or b is None:
            return None, None, None
        gross += b - a
        w = _idle_w(conn, run_id, d)
        idle = None if (idle is None or w is None) else idle + w * window_ns / 1e3   # W x ns / 1e3 = uJ
    dyn = None if idle is None else gross - idle
    return gross, idle, dyn


def _package(meters):
    """The one read meter with no parent and no role; None when there is not exactly one."""
    roots = [d for d, (_, parent, role) in meters.items() if parent is None and role is None]
    return roots[0] if len(roots) == 1 else None


def _rows_for_window(conn, run_id, meters, vals, wall, window):
    """Rows (part, gross, idle, dynamic, meters) of one window, package first and soc_rest last."""
    name, start, end = window
    if start not in wall or end not in wall:
        return []
    ns = wall[end] - wall[start]
    pkg = _package(meters)
    if pkg is None:
        return []
    out = [("package",) + _part(conn, run_id, [pkg], vals, start, end, ns) + (meters[pkg][0],)]
    rest = list(out[0][1:4])
    for role in PART_ROLES:
        doms = sorted(d for d, (_, parent, r) in meters.items() if parent == pkg and r == role)
        if not doms:
            continue
        g, i, y = _part(conn, run_id, doms, vals, start, end, ns)
        out.append((role, g, i, y, "+".join(meters[d][0] for d in doms)))
        rest = [None if (x is None or v is None) else x - v for x, v in zip(rest, (g, i, y))]
    out.append(("soc_rest", rest[0], rest[1], rest[2], None))
    return [(name, ns) + r for r in out]


def compute_energy_parts(run_id, conn):
    """Write the run's energy parts for every window (idempotent: the run's rows are replaced)."""
    if conn is None:
        return 0                     # no store connection (test fakes, dry paths): nothing to write
    if not _has(conn, "run_energy_parts") or not _has(conn, "run_boundary_reads"):
        return 0
    meters = _meters(conn, run_id)
    vals, wall = _reads(conn, run_id)
    rows = []
    for w in WINDOWS:
        rows += _rows_for_window(conn, run_id, meters, vals, wall, w)
    if not rows:
        logger.warning("energy_parts: run=%d no package meter or marks; nothing written", run_id)
    conn.execute("DELETE FROM run_energy_parts WHERE run_id = ?", (run_id,))
    to_int = lambda x: None if x is None else int(round(x))
    for name, ns, part, g, i, y, m in rows:
        conn.execute("INSERT INTO run_energy_parts (run_id, window_name, part, gross_uj, idle_uj, "
                     "dynamic_uj, window_ns, meters, method_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (run_id, name, part, to_int(g), to_int(i), to_int(y), ns, m, METHOD_ID))
    return len(rows)
