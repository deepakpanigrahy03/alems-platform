"""
core/validation/energy_laws.py: evaluates the energy law catalog (config/energy_laws.yaml) on stored values.

Read only. Each law is one SQL in the catalog returning (key, left, right) for the selected runs, which the
SQL sees as sel(run_id) (a CTE: nothing is written). A NULL on either side is "not measured", never a failure.

Author: Deepak Panigrahy
Date: 2026-11-30
Version: 1.0.0
"""
import os
import sqlite3
from pathlib import Path

import yaml

OK, FAIL, UNMEASURED = "holds", "fails", "not measured"
DEFAULT_CATALOG = Path(__file__).resolve().parents[2] / "config" / "energy_laws.yaml"


def load_catalog(path=None):
    """The law catalog as a dict with keys version and laws."""
    with open(path or DEFAULT_CATALOG, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def open_ro(store):
    """Read only connection; a missing store is an error, never an empty database."""
    if not store or not os.path.isfile(str(store)):
        raise FileNotFoundError("store not found: %s" % store)
    return sqlite3.connect("file:%s?mode=ro" % store, uri=True)


def select_runs(conn, run=None, goal=None, since=None, last=20):
    """Run ids of the selection, ascending."""
    if run is not None:
        ids = [run]
    elif goal is not None:
        ids = [r[0] for r in conn.execute(
            "SELECT DISTINCT run_id FROM goal_attempt WHERE goal_id = ? AND run_id > 0", (goal,))]
    elif since:
        ids = [r[0] for r in conn.execute(
            "SELECT run_id FROM runs WHERE datetime(start_time_ns / 1e9, 'unixepoch', 'localtime') >= ?", (since,))]
    else:
        ids = [r[0] for r in conn.execute("SELECT run_id FROM runs ORDER BY run_id DESC LIMIT ?", (last,))]
    return sorted(ids)


def verdict(left, right, op, tol):
    """Status and signed difference (left minus right) of one row."""
    if left is None or right is None:
        return UNMEASURED, None
    d = left - right
    good = abs(d) <= tol if op == "=" else d <= tol
    return (OK if good else FAIL), d


def evaluate(conn, law, ids):
    """Rows (key, left, right, status, difference) of one law, or (None, error text)."""
    if not ids:
        return [], None
    cte = "WITH sel(run_id) AS (VALUES %s) " % ",".join("(%d)" % int(i) for i in ids)
    try:
        rows = conn.execute(cte + law["sql"]).fetchall()
    except sqlite3.Error as exc:
        return None, str(exc)
    return [(k, l, r) + verdict(l, r, law["op"], law["tolerance"]) for k, l, r in rows], None


def evaluate_all(conn, catalog, ids, only=None):
    """[(law, rows, error)] for every law of the catalog (or only the given id)."""
    return [(law,) + evaluate(conn, law, ids) for law in catalog["laws"] if not only or law["id"] == only]


def fmt(value, unit):
    """A value in joules (uJ) or seconds (ns)."""
    if value is None:
        return "empty"
    return ("%.3f J" % (value / 1e6)) if unit == "uJ" else ("%.3f s" % (value / 1e9))


def summary(law, rows):
    """(mark, holds, fails, not measured, worst row text) of one law."""
    n_ok = sum(r[3] == OK for r in rows)
    bad = [r for r in rows if r[3] == FAIL]
    n_un = sum(r[3] == UNMEASURED for r in rows)
    worst = max(bad, key=lambda r: abs(r[4]), default=None)
    note = ("%s %s: %s vs %s" % (law["scope"], worst[0], fmt(worst[1], law["unit"]), fmt(worst[2], law["unit"]))
            if worst else "")
    return ("✗" if bad else "✓"), n_ok, len(bad), n_un, note
