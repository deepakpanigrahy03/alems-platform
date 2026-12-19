"""
core/cli/cmd_show.py: `alems show energy [--goal N | --run N] [--html [PATH]] [--theme dark|white] [--store PATH]`.

The energy of one goal (all attempts and their runs) by the task energy standard, with law verdicts.
Console by default; --html also writes one self contained page (default <store dir>/artifacts/
energy_goal_<N>.html), dark by default, white for print. Read only on the store.
"""
import argparse
import os
import sys

from core.cli.main import register


def _args(argv):
    """Command line: what to show, the selection, and the page options."""
    p = argparse.ArgumentParser(prog="alems show")
    p.add_argument("what", choices=["energy", "thermal"])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--goal", type=int, help="goal id (default: the newest goal)")
    g.add_argument("--run", type=int, help="the goal of this run (a run without a goal is shown alone)")
    p.add_argument("--store", help="store path (default: the resolved store, as for alems run)")
    p.add_argument("--catalog", help="law catalog (default: config/energy_laws.yaml)")
    # nargs="?" with const "": --html alone means the default path, --html PATH a chosen one
    p.add_argument("--html", nargs="?", const="", default=None, help="also write the HTML page (optional path)")
    p.add_argument("--theme", choices=["dark", "white"], default="dark", help="HTML page colours (default dark)")
    return p.parse_args(argv)


def _store(path):
    """The store to show: the given path, or the one `alems run` would write to."""
    if path:
        return path
    from core.storage.resolver import resolve_store
    return str(resolve_store())


def _page_path(m, a, store):
    """Where the page goes: the given path, or the store's artifacts folder named after the goal or run."""
    if a.html:
        return a.html
    name = "energy_goal_%s.html" % m["goal"]["goal_id"] if m["goal"] else "energy_run_%s.html" % a.run
    return os.path.join(os.path.dirname(store), "artifacts", name)


def _write_page(es, m, a, store):
    """Write the HTML page and say where it is; the artifacts folder is made when missing."""
    out = _page_path(m, a, store)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(es.render_html(m, a.theme))
    print("page: %s" % out)


@register("show")
def handle_show(argv):
    """alems show energy: exit 0, or 2 when the store has nothing to show."""
    if argv and argv[0] == "thermal":  # 46.19: thermal subject
        from core.cli.show_thermal import handle as thermal_handle
        raise SystemExit(thermal_handle(argv[1:]))
    from core.validation import energy_laws as el
    from core.validation import energy_show as es
    a = _args(argv)
    store = _store(a.store)
    conn = el.open_ro(store)
    # Machine events flag stale baselines; exclusions explain rows that cannot be recomputed
    m = es.build(conn, el.load_catalog(a.catalog), goal_id=a.goal, run_id=a.run,
                 events=es.load_events(store), exclusions=el.load_exclusions(store))
    m["store"] = str(store)                       # printed first: two stores can hold the same goal id
    if not m["attempts"]:
        print("nothing to show in %s" % store, file=sys.stderr)
        return 2
    es.render_console(m)
    if a.html is not None:
        _write_page(es, m, a, store)
    return 0
