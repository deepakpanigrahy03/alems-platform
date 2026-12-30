"""
core/validation/thermal_laws.py: the thermal law catalog (config/thermal_laws.yaml) on a store, read only.

Same row form as the energy laws (core/validation/energy_laws.py): each law is one read only SQL returning
(key, left, right[, row tolerance]) for the selected runs. The thermal catalog adds a shared prefix (run windows and
the thermal session of each run, CTE rss) and named levels (:stop_c, ...) from its levels block, so no limit lives
in code. A NULL on either side means "not checked" for that row, never a failure. Runs listed in
thermal_exclusions.yaml next to the store are reported as excluded with their reason. Spec: SPEC 46.19 v2.
"""
import os
import sqlite3

import yaml

from core.validation import energy_laws as el

HOLD, FAIL, UNCHECKED, EXCLUDED = "hold", "fail", "unchecked", "excluded"
CATALOG = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "config", "thermal_laws.yaml"))

open_ro = el.open_ro            # one read only connection rule for both subjects
select_runs = el.select_runs    # same --run, --goal, --since, --last selection as the energy subject


def load_catalog(path=None):
    """The catalog dict (version, levels, prefix, laws) from config/thermal_laws.yaml or the given path."""
    with open(path or CATALOG) as fh:
        return yaml.safe_load(fh)


def levels(catalog):
    """{name: value} of the catalog's levels, passed to every law as named SQL parameters.

    A level with from_heatspan names a HeatSpan parameter (times scale), so a law and the trace share one value (B29)."""
    out = {}
    for k, v in (catalog.get("levels") or {}).items():
        if "from_heatspan" in v:
            import heatspan                      # the account's own parameters: heatspan.DEFAULT, as thermal_account uses
            out[k] = float(getattr(heatspan.DEFAULT, v["from_heatspan"])) * float(v.get("scale", 1.0))
        else:
            out[k] = v["value"]
    return out


def load_exclusions(store):
    """[(run ids, law ids, reason)] from thermal_exclusions.yaml next to the store; [] when there is none.

    Format as energy: exclusions: [{runs: "1-27", laws: [H1], reason: "..."}]."""
    path = os.path.join(os.path.dirname(str(store)), "thermal_exclusions.yaml")
    if not os.path.exists(path):
        return []
    with open(path) as fh:
        items = (yaml.safe_load(fh) or {}).get("exclusions") or []
    return [(el._run_set(str(x["runs"])), set(x.get("laws") or []), x.get("reason", "")) for x in items]


def runs_of_session(conn, session_id):
    """Run ids whose t0 lies in the workload window of this thermal session."""
    q = ("SELECT DISTINCT b.run_id FROM te_session s JOIN run_boundary_reads b ON b.mark = 't0' "
         "AND b.mark_wall_ns BETWEEN s.workload_start_ns AND s.workload_end_ns WHERE s.session_id = ? ORDER BY 1")
    ids = [r[0] for r in conn.execute(q, (session_id,))]
    if ids:
        return ids
    from core.validation import thermal_account as ta    # aborted session: the window bounded by its recording (B26)
    try:
        _, _, w0, w1, bounded = ta.session_bounds(conn, session_id)
    except ValueError:
        return []
    if not bounded or w0 is None:
        return []
    return [r[0] for r in conn.execute("SELECT DISTINCT run_id FROM run_boundary_reads WHERE mark = 't0' AND mark_wall_ns "
                                       "BETWEEN ? AND ? ORDER BY 1", (w0, w1))]


def runs_of_goal(conn, goal_id):
    """Run ids of every attempt of the goal, in attempt order."""
    q = "SELECT run_id FROM v_goal_attempt WHERE goal_id = ? AND run_id IS NOT NULL ORDER BY attempt_number, attempt_id"
    return [r[0] for r in conn.execute(q, (goal_id,))]


def query(catalog, law, ids):
    """The full SQL of one law: sel(run_id) over the ids, the shared prefix, then the law's own SQL."""
    sel = "WITH sel(run_id) AS (VALUES %s), " % ",".join("(%d)" % int(i) for i in ids)
    return sel + catalog["prefix"].strip() + "\n" + law["sql"].strip()


def _verdict(law, row):
    """(key, left, right, status, difference) of one returned row."""
    key, left, right = row[0], row[1], row[2]
    tol = row[3] if len(row) > 3 and row[3] is not None else law.get("tolerance", 0)
    if left is None or right is None:
        return key, left, right, UNCHECKED, None
    d = float(left) - float(right)
    good = abs(d) <= tol if law["op"] == "=" else d <= tol
    return key, left, right, HOLD if good else FAIL, d


def _excluded(law, key, exclusions):
    return law.get("scope") == "run" and any(law["id"] in laws and key in runs for runs, laws, _ in exclusions)


def evaluate(conn, catalog, law, ids):
    """[(key, left, right, status, difference)] of one law, or raises sqlite3.Error."""
    return [_verdict(law, r) for r in conn.execute(query(catalog, law, ids), levels(catalog)).fetchall()]


def evaluate_all(conn, catalog, ids, only=None, exclusions=()):
    """[(law, rows, error)] for every law of the catalog (or only the given id), exclusions applied."""
    out = []
    for law in catalog["laws"]:
        if law.get("retired") or (only and law["id"] != only):
            continue
        try:
            rows = evaluate(conn, catalog, law, ids)
            rows = [(k, l, r, EXCLUDED, d) if st == FAIL and _excluded(law, k, exclusions) else (k, l, r, st, d)
                    for k, l, r, st, d in rows]
            out.append((law, rows, None))
        except sqlite3.Error as e:
            out.append((law, None, str(e)[:70]))
    return out


def fmt(value, unit):
    """A value in the law's unit, for tables and --detail."""
    if value is None:
        return "n/a"
    v = float(value)
    if unit == "ns":
        return "%.3f s" % (v / 1e9)
    if unit == "C":
        return "%.1f C" % v
    if unit == "ms":
        return "%.0f ms" % v
    if unit == "%":
        return "%.1f %%" % v
    if unit == "MHz":
        return "%.0f MHz" % v
    if unit == "count":
        return "%d" % v
    return "%g" % v


def summary(law, rows):
    """(mark, rows that hold, fail, not checked, worst failing row) as cmd_validate's law table expects."""
    ok = sum(1 for r in rows if r[3] == HOLD)
    nb = sum(1 for r in rows if r[3] == FAIL)
    un = sum(1 for r in rows if r[3] == UNCHECKED)
    fails = [r for r in rows if r[3] == FAIL]
    note = ""
    if fails:
        k, l, r, _, _ = max(fails, key=lambda x: float("-inf") if x[4] is None else x[4])
        unit = "session" if law.get("scope") == "session" else "run"     # B29: session laws report a session
        note = "%s %s: %s vs %s" % (unit, k, fmt(l, law["unit"]), fmt(r, law["unit"]))
    mark = "x" if nb else ("ok" if ok else "-")
    return mark, ok, nb, un, note
