"""
core/cli/cmd_show.py: `alems show energy [--goal N | --run N] [--html [PATH]] [--theme dark|white] [--store PATH]`.

The energy of one goal (all attempts and their runs) as a tree with law verdicts. Console by default;
--html also writes one self contained page (default <store dir>/artifacts/energy_goal_<N>.html);
--theme white gives a white, print ready page. Read only on the store.
"""
import argparse
import os
import sys

from core.cli.main import register


def _args(argv):
    p = argparse.ArgumentParser(prog="alems show")
    p.add_argument("what", choices=["energy"])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--goal", type=int, help="goal id (default: the newest goal)")
    g.add_argument("--run", type=int, help="the goal of this run (a run without a goal is shown alone)")
    p.add_argument("--store", help="store path (default: the resolved store, as for alems run)")
    p.add_argument("--catalog", help="law catalog (default: config/energy_laws.yaml)")
    p.add_argument("--html", nargs="?", const="", default=None, help="also write the HTML page (optional path)")
    p.add_argument("--theme", choices=["dark", "white"], default="dark", help="HTML page colours (default dark)")
    return p.parse_args(argv)


@register("show")
def handle_show(argv):
    """alems show energy."""
    from core.validation import energy_laws as el
    from core.validation import energy_show as es
    a = _args(argv)
    store = a.store
    if not store:
        from core.storage.resolver import resolve_store
        store = str(resolve_store())
    conn = el.open_ro(store)
    m = es.build(conn, el.load_catalog(a.catalog), goal_id=a.goal, run_id=a.run)
    if not m["attempts"]:
        print("nothing to show in %s" % store, file=sys.stderr)
        return 2
    es.render_console(m)
    if a.html is not None:
        name = "energy_goal_%s.html" % m["goal"]["goal_id"] if m["goal"] else "energy_run_%s.html" % a.run
        out = a.html or os.path.join(os.path.dirname(store), "artifacts", name)
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(es.render_html(m, a.theme))
        print("page: %s" % out)
    return 0
