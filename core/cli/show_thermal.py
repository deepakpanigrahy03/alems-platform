"""
core/cli/show_thermal.py: `alems show thermal [--store DB] (--run N | --goal N | --session N) [--view goal|attempt]
[--export DIR] [--heatguard DIR] [--html [PATH]] [--theme dark|white]`.

Console view of one thermal session, read only (SPEC 46.19 v2 section 6 with the HeatSpan delta):
  header     store, catalog, HeatSpan version, method ids, parameter hash, baseline and its source
  trust      per run: start, peak and headroom of the hottest chip zone, GPU throttle time, lowest GPU clock under
             load, NVML margin, levels in force (heatguard when given, else profile); firmware fields as status only
  heat cost  session view: exposure (TEG), cycling (TCG: continuous, pieces, goals isolated and allocated, reset,
             omitted), successful goals per hour, per success values (TESG, TCSG), time above thresholds
  by goal    each goal and attempt: outcome, start, peak, rise, exposure, cycling alone and allocated, coverage
  laws       trust laws and HeatSpan's A1 to A9
Every heat cost number is HeatSpan's (heatspan.account); A-LEMS computes none. --export writes HeatSpan's plain input
files for a parity check with `heatspan report`. HTML comes in 46.19 step 5.
"""
import argparse


def _args(argv):
    p = argparse.ArgumentParser(prog="alems show thermal")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=int)
    g.add_argument("--goal", type=int)
    g.add_argument("--session", type=int, help="thermal session id (te_session)")
    p.add_argument("--store", help="store path (default: the resolved store, as for alems run)")
    p.add_argument("--catalog", help="law catalog (default: config/thermal_laws.yaml)")
    p.add_argument("--view", choices=["goal", "attempt"], default="goal", help="windows that own time (default goal)")
    p.add_argument("--export", help="write temps.csv and windows.csv for `heatspan report` (parity)")
    p.add_argument("--heatguard", help="heatguard output folder (format 1 files)")
    p.add_argument("--html", nargs="?", const="", default=None, help="HTML page (46.19 step 5)")
    p.add_argument("--theme", choices=["dark", "white"], default="dark")
    return p.parse_args(argv)


def _n(x, f="%.1f"):
    return "n/a" if x is None else f % x


def _session(ta, conn, a):
    if a.session is not None:
        return a.session
    if a.goal is not None:
        return ta.session_of_goal(conn, a.goal)
    return ta.session_of_run(conn, a.run)


def _trust(ids, results, rw, hg):
    from rich.console import Console
    from rich.table import Table
    from core.validation import heatguard_files as hgf
    laws = {law["id"]: {k: (l, r, st) for k, l, r, st, _ in rows or []} for law, rows, _ in results}
    t = Table(title="trust per run", box=None, header_style="bold", pad_edge=False)
    for h in ("run", "start C", "peak C", "stop C", "headroom C", "throttle s", "min clock MHz", "min margin C", "levels"):
        t.add_column(h, justify="left" if h in ("run", "levels") else "right")
    for run in ids:
        g = lambda law, side: (laws.get(law, {}).get(run) or (None, None, None))[side]
        peak, stop, thr = g("peak_below_stop", 0), g("peak_below_stop", 1), g("no_gpu_throttle", 0)
        wid, w = hgf.watchdog_at(hg, rw.get(run, (0,))[0] or 0) if hg and hg.get("read") else (None, None)
        t.add_row(str(run), _n(g("start_temperature", 0)), _n(peak), _n(stop),
                  "n/a" if peak is None or stop is None else "%.1f" % (float(stop) - float(peak)),
                  "n/a" if thr is None else ("[red]%.3f[/]" % (thr / 1e9) if thr else "0"),
                  _n(g("gpu_clock_floor", 1), "%.0f"), _n(g("gpu_temperature_margin", 1), "%.0f"),
                  "heatguard %s" % wid if w and w.get("levels") else "profile")
    Console().print(t)


def _cost(acc, info):
    from rich.console import Console
    from rich.table import Table
    t = Table(title="heat cost, session (%s view)" % info["view"], box=None, header_style="bold", pad_edge=False)
    t.add_column("quantity")
    t.add_column("value", justify="right")
    t.add_column("note")
    rows = [
        ("exposure TEG (eq s)", _n(acc.exposure, "%.2f"), "positive part %s" % _n(acc.exposure_pos, "%.2f")),
        ("cycling TCG continuous (eq cycles)", "%.3f" % acc.cycling, "counted once per stretch"),
        ("  counted on pieces", "%.3f" % acc.cycling_pieces, "reset = %.3f" % acc.reset),
        ("  counted on goal pieces", "%.3f" % acc.cycling_goal_pieces, "omitted = %.3f" % acc.omitted),
        ("  goals isolated", "%.3f" % acc.cycling_goals_isolated, ""),
        ("  goals allocated", "%.3f" % acc.cycling_goals_allocated, "policy %s" % acc.policy),
        ("goals judged, successful", "%d, %d" % (acc.n_judged, acc.n_success), "%d unscored" % acc.n_unscored),
        ("successful goals per hour", _n(acc.goals_per_hour, "%.2f"),
         "%.0f of %.0f s observed" % (acc.observed_s, acc.duration_s)),
        ("TESG session / goals", "%s / %s" % (_n(acc.tesg_session, "%.2f"), _n(acc.tesg_goals, "%.2f")),
         "exposure per successful goal"),
        ("TCSG session", _n(acc.tcsg_session, "%.3f"), "cycling per successful goal"),
        ("TCSG goals isolated / allocated", "%s / %s" % (_n(acc.tcsg_goals_isolated, "%.3f"),
                                                         _n(acc.tcsg_goals_allocated, "%.3f")), ""),
    ]
    rows += [("time above %s C" % th, "%.0f s" % s, "") for th, s in sorted(acc.above_s.items())]
    rows += [("  residual cycling, %s" % k, "%.3f" % v, "") for k, v in sorted(acc.residual_by_kind.items())]
    if acc.zone_degraded_s:
        rows.append(("time with an expected zone missing", "%.0f s" % acc.zone_degraded_s, ""))
    for r in rows:
        t.add_row(*r)
    Console().print(t)
    for k, v in sorted(acc.reasons.items()):
        print("  %s: %s" % (k, v))


def _by_goal(acc, info, goal=None):
    from rich.console import Console
    from rich.table import Table
    parent = {w.id: w.parent for w in info["windows"]}
    keep = None if goal is None else "goal:%s" % goal
    t = Table(title="by goal and attempt", box=None, header_style="bold", pad_edge=False)
    for h in ("window", "outcome", "start C", "peak C", "rise C", "TEG eq s", "TCG alone", "TCG allocated",
              "s >85 C", "s >92 C", "coverage", "note"):
        t.add_column(h, justify="left" if h in ("window", "outcome", "note") else "right")
    for w in acc.windows:
        if w.kind not in ("goal", "attempt") or (keep and keep not in (w.id, parent.get(w.id))):
            continue
        out = {True: "[green]success[/]", False: "[red]failure[/]", None: "unscored"}[w.success]
        t.add_row(w.id if w.kind == "goal" else "  " + w.id, out, _n(w.start_c), _n(w.peak_c), _n(w.rise_c),
                  _n(w.exposure, "%.2f"), "%.3f" % w.cycling_isolated, "%.3f" % w.cycling_allocated,
                  "%.0f" % w.above_s.get("85", 0.0), "%.0f" % w.above_s.get("92", 0.0), _n(w.coverage, "%.2f"), w.reason)
    Console().print(t)


def handle(argv):
    """Entry from cmd_show: returns the exit code."""
    from core.cli import cmd_validate as cv
    from core.cli.validate_thermal import heatguard_levels, run_windows
    from core.validation import thermal_account as ta
    from core.validation import thermal_laws as tl
    a = _args(argv)
    store = cv._store(a.store)
    conn = tl.open_ro(store)
    sid = _session(ta, conn, a)
    if sid is None:
        print("no thermal session holds this selection")
        return 2
    ids = tl.runs_of_session(conn, sid)
    catalog = tl.load_catalog(a.catalog)
    results = tl.evaluate_all(conn, catalog, ids, exclusions=tl.load_exclusions(store)) if ids else []
    rw = run_windows(tl, conn, catalog, ids) if ids else {}
    try:
        acc, info = ta.account(conn, sid, ids, a.view)
    except RuntimeError as e:
        acc, info = None, {"baseline_c": None, "baseline_source": str(e), "zones": [], "notes": [str(e)]}
    print("store %s · catalog %s · session %s · runs %s" % (store, catalog.get("version"), sid,
          "%d to %d (%d)" % (min(ids), max(ids), len(ids)) if ids else "none"))
    if acc is not None:
     print("HeatSpan %s · params %s · %s" % (acc.version, acc.params_hash[:16],
          ", ".join("%s %s" % kv for kv in sorted(acc.methods.items()))))
    print("baseline: %s (%s)" % (_n(info["baseline_c"]), info["baseline_source"]))
    print("zones %s · levels fallback: %s" % (",".join(map(str, info["zones"])),
          ", ".join("%s %s" % kv for kv in tl.levels(catalog).items())))
    hg = heatguard_levels(results, a.heatguard, tl, rw) if a.heatguard else None
    print()
    _trust(ids, results, rw, hg)
    fw = conn.execute("SELECT signal_id, min(value_int), max(value_int) FROM te_signal_samples WHERE session_id = ? "
                      "AND signal_id IN ('spbm:prochot', 'spbm:pl_level') GROUP BY 1", (sid,)).fetchall()
    if fw:
        print("firmware: %s  (status flag, not a throttle signal on this machine)" %
              ", ".join("%s %s" % (s.split(":")[1], lo if lo == hi else "%s..%s" % (lo, hi)) for s, lo, hi in fw))
    if hg and hg.get("read") and acc is not None:
        from core.validation import heatguard_files as hgf
        marks = hgf.marks_between(hg, info["start_ns"], info["end_ns"])
        print("heatguard marks in the session: %d" % len(marks))
        for m in marks[:12]:
            print("  %8.1f s  %s %s %s" % ((m[0] - info["start_ns"]) / 1e9, m[1], m[3] or "", "" if m[4] is None else m[4]))
    print()
    acc_rows = []
    if acc is None:
        print("heat cost: " + ta.MISSING)
    else:
        _cost(acc, info)
        print()
        _by_goal(acc, info, a.goal)
        print()
        acc_rows, _ = ta.law_results(conn, tl, {sid: ids}, cache={sid: acc})
    cv._table(tl, results + acc_rows)
    for n in info["notes"]:
        print("note: %s" % n)
    print("not recorded: room temperature, fan speed, component temperatures"
          + ("" if a.heatguard else ", heatguard files (no --heatguard given)"))
    if a.export and acc is not None:
        print("export: " + ta.export(info, a.export))
    if a.html is not None:
        print("HTML page: 46.19 step 5, not built yet")
    return 0
