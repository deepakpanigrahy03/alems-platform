"""
core/cli/cmd_validate.py: `alems validate energy [--run N | --goal N | --since T | --last N] [--detail] [--law ID]`.

Evaluates the energy law catalog (config/energy_laws.yaml) on the resolved store (same store as `alems run`),
read only. One table row per law: rule, rows that hold, fail, are not measured, and the worst failing row.
Exit code 1 when any row fails.
"""
import argparse
import sys

from core.cli.main import register


def _args(argv):
    """Command line: action energy and the run selection."""
    p = argparse.ArgumentParser(prog="alems validate")
    p.add_argument("action", choices=["energy"])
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


def _table(results):
    """Rich table, grouped by the catalog's groups."""
    from rich.console import Console
    from rich.table import Table
    from core.validation import energy_laws as el
    t = Table(box=None, pad_edge=False, header_style="bold")
    for c, j in (("", "left"), ("law", "left"), ("rule", "left"), ("hold", "right"), ("fail", "right"),
                 ("n/a", "right"), ("worst", "left")):
        t.add_column(c, justify=j, no_wrap=True)
    group, failed = None, 0
    for law, rows, err in results:
        if law.get("group") != group:
            group = law.get("group")
            t.add_row("", "[dim]%s[/]" % group, "", "", "", "", "")
        if err:
            t.add_row("[yellow]?[/]", law["id"], law.get("rule", law["name"]), "", "", "", "[yellow]%s[/]" % err)
            continue
        mark, ok, nb, un, note = el.summary(law, rows)
        failed += nb
        t.add_row("[%s]%s[/]" % ("red" if nb else "green", mark), law["id"], law.get("rule", law["name"]),
                  str(ok), "[red]%d[/]" % nb if nb else "0", str(un or ""), "[red]%s[/]" % note if note else "")
    Console().print(t)
    return failed


@register("validate")
def handle_validate(argv):
    """alems validate energy."""
    from core.validation import energy_laws as el
    a = _args(argv)
    store = a.store
    if not store:
        from core.storage.resolver import resolve_store
        store = str(resolve_store())
    catalog = el.load_catalog(a.catalog)
    conn = el.open_ro(store)
    ids = el.select_runs(conn, a.run, a.goal, a.since, a.last)
    if not ids:
        print("no runs selected in %s" % store, file=sys.stderr)
        return 2
    print("%s · %s · %d runs (%d to %d)" % (store, catalog["version"], len(ids), ids[0], ids[-1]))
    results = el.evaluate_all(conn, catalog, ids, a.law)
    failed = _table(results)
    if a.detail:
        for law, rows, _ in results:
            for key, left, right, st, d in rows or []:
                if st == el.FAIL:
                    print("  %s %s %s: %s vs %s" % (law["id"], law["scope"], key,
                                                   el.fmt(left, law["unit"]), el.fmt(right, law["unit"])))
    print("all laws hold" if failed == 0 else "%d rows fail" % failed)
    return 1 if failed else 0
