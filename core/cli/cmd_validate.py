"""
core/cli/cmd_validate.py: `alems validate energy [--run N | --goal N | --since T | --last N] [--detail] [--law ID]`.

Evaluates the energy law catalog (config/energy_laws.yaml) on the resolved store (the same store as
`alems run`), read only. One table row per law: rule, rows that hold, fail, are not checked, and the worst
failing row. Excluded rows (energy_exclusions.yaml next to the store) are listed with their reasons.
Exit code 1 when any row fails, 2 when nothing is selected.
"""
import argparse
import sys

from core.cli.main import register

# Columns of the law table: (header, alignment); the order is the reading order of a verdict
COLUMNS = (("", "left"), ("law", "left"), ("rule", "left"), ("hold", "right"), ("fail", "right"),
           ("n/a", "right"), ("worst", "left"))


def _args(argv):
    """Command line: action energy and the run selection (one of run, goal, since, last)."""
    p = argparse.ArgumentParser(prog="alems validate")
    p.add_argument("action", choices=["energy", "thermal"])
    p.add_argument("--store", help="store path (default: the resolved store, as for alems run)")
    p.add_argument("--catalog", help="law catalog (default: config/energy_laws.yaml)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--run", type=int)
    g.add_argument("--goal", type=int)
    g.add_argument("--since", help='runs started at or after local time "YYYY-MM-DD HH:MM"')
    g.add_argument("--last", type=int, default=20, help="the last N runs (default 20)")
    p.add_argument("--detail", action="store_true", help="list every failing row")
    p.add_argument("--law", help="only this law id")
    return p.parse_args(argv)


def _store(path):
    """The store to judge: the given path, or the one `alems run` would write to."""
    if path:
        return path
    from core.storage.resolver import resolve_store
    return str(resolve_store())


def _law_row(el, law, rows, err):
    """(cells, failing row count) of one law in the table; a law whose SQL fails shows its error in amber."""
    rule = law.get("rule", law["name"])
    if err:
        return ("[yellow]?[/]", law["id"], rule, "", "", "", "[yellow]%s[/]" % err), 0
    mark, ok, nb, un, note = el.summary(law, rows)
    cells = ("[%s]%s[/]" % ("red" if nb else "green", mark), law["id"], rule, str(ok),
             "[red]%d[/]" % nb if nb else "0", str(un or ""), "[red]%s[/]" % note if note else "")
    return cells, nb


def _table(el, results):
    """Print the law table, one heading row per catalog group; returns the number of failing rows."""
    from rich.console import Console
    from rich.table import Table
    t = Table(box=None, pad_edge=False, header_style="bold")
    for name, justify in COLUMNS:
        t.add_column(name, justify=justify, no_wrap=True)
    group, failed = None, 0
    for law, rows, err in results:
        if law.get("group") != group:                 # laws are grouped in catalog order (run, parts, ...)
            group = law.get("group")
            t.add_row("", "[dim]%s[/]" % group, "", "", "", "", "")
        cells, nb = _law_row(el, law, rows, err)
        failed += nb
        t.add_row(*cells)
    Console().print(t)
    return failed


def _print_failures(el, results):
    """--detail: every failing row with both sides in the law's unit."""
    fails = [(law, row) for law, rows, _ in results for row in rows or [] if row[3] == el.FAIL]
    for law, (key, left, right, _, _) in fails:
        print("  %s %s %s: %s vs %s" % (law["id"], law["scope"], key, el.fmt(left, law["unit"]), el.fmt(right, law["unit"])))


def _print_exclusions(el, results, exclusions):
    """The count of excluded rows and each exclusion's reason, so an excluded row is never silent."""
    n_ex = sum(1 for _, rows, _ in results for r in rows or [] if r[3] == el.EXCLUDED)
    if not n_ex:
        return
    print("excluded rows: %d (energy_exclusions.yaml next to the store)" % n_ex)
    for _, laws, reason in exclusions:
        print("  %s: %s" % ("/".join(sorted(laws)), reason))


@register("validate")
def handle_validate(argv):
    """alems validate energy: exit 0 when every checked row holds, 1 when any fails, 2 when nothing is selected."""
    if argv and argv[0] == "thermal":  # 46.19: thermal subject
        from core.cli.validate_thermal import handle as thermal_handle
        raise SystemExit(thermal_handle(argv[1:]))
    from core.validation import energy_laws as el
    a = _args(argv)
    store = _store(a.store)
    catalog = el.load_catalog(a.catalog)
    conn = el.open_ro(store)
    ids = el.select_runs(conn, a.run, a.goal, a.since, a.last)
    if not ids:
        print("no runs selected in %s" % store, file=sys.stderr)
        return 2
    print("%s · %s · %d runs (%d to %d)" % (store, catalog["version"], len(ids), ids[0], ids[-1]))
    exclusions = el.load_exclusions(store)
    results = el.evaluate_all(conn, catalog, ids, a.law, exclusions)
    failed = _table(el, results)
    if a.detail:
        _print_failures(el, results)
    _print_exclusions(el, results, exclusions)
    print("all laws hold" if failed == 0 else "%d rows fail" % failed)
    return 1 if failed else 0
