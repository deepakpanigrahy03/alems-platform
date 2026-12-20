"""
core/validation/energy_laws.py: evaluates the energy law catalog (config/energy_laws.yaml) on stored values.

Read only. Each law is one SQL in the catalog returning (key, left, right[, row tolerance]) for the selected
runs, which the SQL sees as sel(run_id): a CTE, so nothing is ever written. A NULL on either side is
"not measured", never a failure. Runs listed in energy_exclusions.yaml next to the store are reported as
excluded, with the reason, instead of failing (only values that cannot be recomputed belong there).

Author: Deepak Panigrahy
Date: 2026-11-30
Version: 1.1.0
"""
import os
import sqlite3
from pathlib import Path

import yaml

# Row status values: the order of the words is the order of the console columns
OK, FAIL, UNMEASURED, EXCLUDED = "holds", "fails", "not measured", "excluded"
# The catalog sits in the engine config, beside the other energy settings
DEFAULT_CATALOG = Path(__file__).resolve().parents[2] / "config" / "energy_laws.yaml"


def load_catalog(path=None):
    """The law catalog as a dict with keys version and laws."""
    with open(path or DEFAULT_CATALOG, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _run_set(text):
    """Run ids from text like "1-27, 30": ranges are inclusive."""
    parts = [p.strip() for p in str(text).split(",") if p.strip()]
    runs = set()
    for p in parts:
        a, _, b = p.partition("-")            # "5" gives ("5", "", ""): a single run
        runs.update(range(int(a), int(b or a) + 1))
    return runs


def load_exclusions(store):
    """[(run ids, law ids, reason)] from energy_exclusions.yaml next to the store; [] when there is none.

    Format: exclusions: [{runs: "1-27", laws: [R2], reason: "..."}]. Exclusions apply to run scope laws only:
    a goal or attempt law stays checked, because goal values are always recomputable from runs."""
    path = os.path.join(os.path.dirname(str(store)), "energy_exclusions.yaml")
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as fh:
        items = (yaml.safe_load(fh) or {}).get("exclusions") or []
    return [(_run_set(e.get("runs", "")), set(e.get("laws") or []), e.get("reason", "")) for e in items]


def open_ro(store):
    """Read only connection; a missing store is an error, never an empty database created by accident."""
    if not store or not os.path.isfile(str(store)):
        raise FileNotFoundError("store not found: %s" % store)
    # mode=ro: a validation must never be able to change the store it judges
    return sqlite3.connect("file:%s?mode=ro" % store, uri=True)


def select_runs(conn, run=None, goal=None, since=None, last=20):
    """Run ids of the selection, ascending: one run, one goal's runs, runs since a local time, or the last N."""
    if run is not None:
        return [run]
    if goal is not None:
        sql, args = "SELECT DISTINCT run_id FROM v_goal_attempt WHERE goal_id = ? AND run_id > 0", (goal,)
    elif since:
        sql, args = "SELECT run_id FROM runs WHERE datetime(start_time_ns / 1e9, 'unixepoch', 'localtime') >= ?", (since,)
    else:
        sql, args = "SELECT run_id FROM runs ORDER BY run_id DESC LIMIT ?", (last,)
    return sorted(r[0] for r in conn.execute(sql, args))


def verdict(left, right, op, tol, pct=None):
    """(status, left minus right) of one row; tolerance is absolute, or pct of |right| when that is larger."""
    if left is None or right is None:
        return UNMEASURED, None
    if pct:
        tol = max(tol, abs(right) * pct / 100.0)
    d = left - right
    # "=" laws hold within tolerance both ways; "<=" laws only limit how far left may exceed right
    good = abs(d) <= tol if op == "=" else d <= tol
    return (OK if good else FAIL), d


def _row_verdict(law, row):
    """(key, left, right, status, difference) of one SQL row; a fourth column is a per row tolerance."""
    key, left, right = row[:3]
    tol = law["tolerance"]
    if len(row) > 3 and row[3] is not None:
        tol = max(tol, row[3])                # e.g. two reading intervals x power at the task edges
    return (key, left, right) + verdict(left, right, law["op"], tol, law.get("tolerance_pct"))


def evaluate(conn, law, ids):
    """Rows (key, left, right, status, difference) of one law, or (None, error text) when the SQL fails."""
    if not ids:
        return [], None
    # The selection is inlined as a VALUES list: a CTE needs no temp table, so mode=ro is enough
    cte = "WITH sel(run_id) AS (VALUES %s) " % ",".join("(%d)" % int(i) for i in ids)
    try:
        rows = conn.execute(cte + law["sql"]).fetchall()
    except sqlite3.Error as exc:
        return None, str(exc)                 # e.g. a store without the law's table: reported, not raised
    return [_row_verdict(law, row) for row in rows], None


def _is_excluded(law, key, exclusions):
    """True when a run scope row of this law is listed in the store's exclusions."""
    return law["scope"] == "run" and any(law["id"] in laws and key in runs for runs, laws, _ in exclusions)


def _mark_excluded(law, rows, exclusions):
    """Failing rows that are excluded become EXCLUDED; every other row is unchanged."""
    return [(k, l, r, EXCLUDED, d) if st == FAIL and _is_excluded(law, k, exclusions) else (k, l, r, st, d)
            for k, l, r, st, d in rows]


def evaluate_all(conn, catalog, ids, only=None, exclusions=()):
    """[(law, rows, error)] for every law of the catalog (or only the given id), exclusions applied."""
    laws = [law for law in catalog["laws"] if not only or law["id"] == only]
    out = []
    for law in laws:
        rows, err = evaluate(conn, law, ids)
        out.append((law, _mark_excluded(law, rows, exclusions) if rows else rows, err))
    return out


def _fmt_energy(value):
    """Microjoules in the unit that keeps the digits (never a misleading 0.000 J)."""
    a = abs(value)
    if a == 0:
        return "0 J"
    if a >= 1e6:
        return "%.3f J" % (value / 1e6)
    return ("%.3f mJ" % (value / 1e3)) if a >= 1e3 else ("%.0f µJ" % value)


def _fmt_time(value):
    """Nanoseconds in s, ms or µs."""
    a = abs(value)
    if a == 0:
        return "0 s"
    if a >= 1e9:
        return "%.3f s" % (value / 1e9)
    return ("%.3f ms" % (value / 1e6)) if a >= 1e6 else ("%.0f µs" % (value / 1e3))


def fmt(value, unit):
    """A stored value for people: uJ as energy, ns as time, any other unit as a count; empty stays 'empty'."""
    if value is None:
        return "empty"
    if unit == "uJ":
        return _fmt_energy(value)
    if unit == "ns":
        return _fmt_time(value)
    return "%g %s" % (value, unit)                # counts (tokens, calls, marks, runs) with their unit


def summary(law, rows):
    """(mark, holds, fails, not checked, worst failing row text) of one law; excluded rows count as not checked."""
    n_ok = sum(r[3] == OK for r in rows)
    bad = [r for r in rows if r[3] == FAIL]
    n_un = sum(r[3] in (UNMEASURED, EXCLUDED) for r in rows)
    # the worst row is the one furthest from its right side, in the law's own unit
    worst = max(bad, key=lambda r: abs(r[4]), default=None)
    note = ("%s %s: %s vs %s" % (law["scope"], worst[0], fmt(worst[1], law["unit"]), fmt(worst[2], law["unit"]))
            if worst else "")
    return ("✗" if bad else "✓"), n_ok, len(bad), n_un, note
