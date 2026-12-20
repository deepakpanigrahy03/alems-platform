"""
core/cli/validate_thermal.py: `alems validate thermal [--store DB] [--run N | --goal N | --session N | --since T |
--last N] [--detail] [--law ID] [--heatguard DIR] [--no-accounting]`.

Evaluates the thermal trust laws (config/thermal_laws.yaml: recording, run, environment) and HeatSpan's accounting
laws A1 to A9 per thermal session (core/validation/thermal_account.py), read only, with the same table as
`alems validate energy`. With --heatguard, peak_below_stop and start_temperature are judged against each run's own
heatguard levels (format 1 files); runs without them keep the profile fallback. Exit code 1 when any row fails,
2 when nothing is selected. Spec: SPEC 46.19 v2 and the HeatSpan delta.
"""
import os
import argparse


def _args(argv):
    p = argparse.ArgumentParser(prog="alems validate thermal")
    p.add_argument("--store", help="store path (default: the resolved store, as for alems run)")
    p.add_argument("--catalog", help="law catalog (default: config/thermal_laws.yaml)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--run", type=int)
    g.add_argument("--goal", type=int)
    g.add_argument("--session", type=int, help="thermal session id (te_session)")
    g.add_argument("--since", help='runs started at or after local time "YYYY-MM-DD HH:MM"')
    g.add_argument("--last", type=int, default=20, help="the last N runs (default 20)")
    p.add_argument("--detail", action="store_true", help="list every failing row")
    p.add_argument("--law", help="only this law id")
    p.add_argument("--heatguard", help="heatguard output folder (format 1 files)")
    p.add_argument("--no-accounting", action="store_true", help="skip HeatSpan's laws A1 to A9")
    return p.parse_args(argv)


def select(tl, conn, a):
    if a.session is not None:
        return tl.runs_of_session(conn, a.session)
    if a.goal is not None:
        return tl.runs_of_goal(conn, a.goal)
    return tl.select_runs(conn, run=a.run, since=a.since, last=a.last)


def run_windows(tl, conn, catalog, ids):
    """{run: (t0, session)} through the catalog's own prefix."""
    q = tl.query(catalog, {"sql": "SELECT run_id, t0, session_id FROM rss"}, ids)
    return {r[0]: (r[1], r[2]) for r in conn.execute(q)}


def heatguard_levels(results, folder, tl, rw):
    """Read heatguard files and judge the two level laws per run; prints what was read."""
    from core.validation import heatguard_files as hgf
    hg = hgf.read(folder)
    if not hg["read"]:
        print("heatguard %s: not read (%s)" % (folder, hg["reason"]))
        return hg
    used = hgf.override(results, hg, {k: v[0] for k, v in rw.items()}, tl.HOLD, tl.FAIL)
    vers = sorted({w.get("version") or "unknown" for w in hg["watchdogs"].values()})
    print("heatguard %s: %d watchdogs (versions %s); levels from heatguard for %d of %d runs, the rest profile fallback"
          % (folder, len(hg["watchdogs"]), ", ".join(vers), len(used), len(rw)))
    for s in hg["skipped"]:
        print("  skipped %s" % s)
    return hg


def platforms(conn, ids, results, tl):
    """Resolve each run's platform (heatguard profiles), judge the level laws against it, print it once per platform."""
    from core.validation import thermal_platforms as tp
    plat = tp.runs_platform(conn, ids)
    tp.apply_levels(results, plat, tl.HOLD, tl.FAIL, tl.UNCHECKED)
    seen = {}
    for run, p in plat.items():
        seen.setdefault(p["label"], [p, 0])[1] += 1
    for lab, (p, n) in seen.items():
        lv = ", ".join("%s %s" % (k, tp.value(p["profile"], k)) for k in ("stop_c", "start_cap_c", "clock_throttle_mhz")
                       if tp.value(p["profile"], k) is not None) or "no levels: level laws not checked"
        print("platform %s · %d runs · %s · matched by %s%s · %s" % (
            lab, n, p["source"], p["how"], " (inferred: %s)" % "; ".join(p["inferred"]) if p["inferred"] else "", lv))
    if not plat:
        print("platform: hardware_config missing; level laws not checked")
    return plat


def handle(argv):
    """Entry from cmd_validate: returns the exit code."""
    from core.cli import cmd_validate as cv
    from core.validation import thermal_laws as tl
    a = _args(argv)
    store = cv._store(a.store)
    conn = tl.open_ro(store)
    ids = select(tl, conn, a)
    if not ids:
        print("no runs selected")
        return 2
    catalog = tl.load_catalog(a.catalog)
    exclusions = tl.load_exclusions(store)
    print("%s · %s · %d runs (%d to %d)" % (os.path.basename(os.path.dirname(os.path.abspath(str(store)))) or "store",
                                            catalog.get("version"), len(ids), min(ids), max(ids)))
    results = tl.evaluate_all(conn, catalog, ids, only=a.law, exclusions=exclusions)
    rw = run_windows(tl, conn, catalog, ids)
    plat = platforms(conn, ids, results, tl)
    if a.heatguard:
        heatguard_levels(results, a.heatguard, tl, rw)
    if not a.no_accounting:
        from core.validation import thermal_account as ta
        sessions = {}
        for run, (_, sid) in rw.items():
            if sid is not None:
                sessions.setdefault(sid, []).append(run)
        acc_results, errors = ta.law_results(conn, tl, sessions)
        results += [r for r in acc_results if not a.law or r[0]["id"] == a.law]
        for e in errors:
            print("  accounting not computed: %s" % e)
    failed = cv._table(tl, results)
    if a.detail:
        for law, rows, _ in results:
            for k, l, r, st, _ in rows or []:
                if st == tl.FAIL:
                    print("  %s %s %s: %s vs %s" % (law["id"], "session" if law.get("scope") == "session" else "run",
                                                   k, tl.fmt(l, law["unit"]), tl.fmt(r, law["unit"])))
    for runs, laws, reason in exclusions:
        print("  excluded runs %s for %s: %s" % (sorted(runs)[:3], ",".join(sorted(laws)), reason))
    print("all laws hold" if failed == 0 else "%d rows fail" % failed)
    return 1 if failed else 0
