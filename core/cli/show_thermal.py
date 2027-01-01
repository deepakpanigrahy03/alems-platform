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
import os


def _args(argv):
    p = argparse.ArgumentParser(
        prog="alems show thermal",
        description="Thermal report at one level. --goal N: GOAL LEVEL, that goal only (signature, swings, attempts, its trust laws, one line of session context). --session N: SESSION LEVEL, every goal of the session. --run N: the session level of the session that holds the run. --compare A B: two goals side by side.",
        epilog="examples: alems show thermal --goal 3009 · alems show thermal --session 447 --html · alems show thermal --session 447 --export DIR (goals.csv, temps.csv, windows.csv)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--board", help="leaderboard folder: one sub folder per machine from --all; writes its index.html")
    g.add_argument("--all", action="store_true", help="every session with runs: one page each plus index.html (needs --out)")
    g.add_argument("--run", type=int, help="session level of the session holding this run")
    g.add_argument("--goal", type=int, help="GOAL LEVEL: this goal only (goal_execution id)")
    g.add_argument("--session", type=int, help="SESSION LEVEL: every goal of this thermal session (te_session id)")
    g.add_argument("--compare", type=int, nargs=2, metavar=("A", "B"), help="GOAL LEVEL: two goals side by side")
    p.add_argument("--store", help="store path (default: the resolved store, as for alems run)")
    p.add_argument("--catalog", help="law catalog (default: config/thermal_laws.yaml)")
    p.add_argument("--view", choices=["goal", "attempt"], default="goal", help="windows that own time (default goal)")
    p.add_argument("--export", help="write temps.csv and windows.csv for `heatspan report` (parity), and goals.csv (one row per goal)")
    p.add_argument("--heatguard", help="heatguard output folder (format 1 files)")
    p.add_argument("--html", nargs="?", const="", default=None, help="HTML page (46.19 step 5)")
    p.add_argument("--theme", choices=["dark", "white"], default="dark")
    p.add_argument("--out", help="folder for --all (pages and index.html)")
    p.add_argument("--sessions", help="with --all: session range A-B; only these sessions are written")
    p.add_argument("--goal-links", action="store_true", help=argparse.SUPPRESS)   # session page links goal pages
    p.add_argument("--public", action="store_true", help="kept for old commands; the store name without paths is now always used")
    p.add_argument("--store-name", help="name printed for the store on published pages (default: its folder name)")
    p.add_argument("--machine-name", help="name printed for the machine on published pages (default: the platform label)")
    return p.parse_args(argv)


def _per(total, n):
    """Ratio of a HeatSpan session total to a goal count; None when undefined."""
    return None if total is None or not n else total / n


def schema_of(conn):
    """The store's schema: highest vNNN_ schema file in migration_history, else max(schema_version), else None."""
    import re
    best = None
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(migration_history)")]
        for row in conn.execute("SELECT %s FROM migration_history" % ", ".join(cols)) if cols else []:
            for v in row:
                m = re.match(r"v(\d{3})_", str(v or "").split("/")[-1])   # core schema files: v001_ to v999_
                if m:
                    best = max(best or 0, int(m.group(1)))
    except Exception:
        best = None
    if best is None:
        try:
            best = conn.execute("SELECT max(version) FROM schema_version").fetchone()[0]
        except Exception:
            best = None
    return best


_PUBLIC = {"store": None, "machine": None}     # --store-name and --machine-name of the current command


def store_label(store):
    """Store shown in every output: --store-name when given, else its sandbox folder name only (never a path, host or user)."""
    return _PUBLIC["store"] or os.path.basename(os.path.dirname(os.path.abspath(str(store)))) or "store"


def public_names(plat):
    """With --machine-name, every platform label reads that name (pages, index rows and board totals)."""
    if _PUBLIC["machine"]:
        for p in (plat or {}).values():
            p["label"] = _PUBLIC["machine"]
    return plat


def public_line(conn, store, catalog, plat):
    """First line for published reports: store name, schema, machine; no local paths, users or hosts."""
    import os
    name = store_label(store)
    sv = schema_of(conn)
    machines = sorted({p["label"] for p in plat.values()}) or ["machine n/a"]
    return "store %s%s · machine %s · %s" % (name, " · schema %s" % sv if sv else "", ", ".join(machines), catalog.get("version"))


def _n(x, f="%.1f"):
    if isinstance(x, str):                 # a label such as "unreliable (coverage 6%)"
        return x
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
                  ("heatguard %s" % wid if w and w.get("levels") else "profile")
                  + (" · STOP BREACHED" if peak is not None and stop is not None and float(peak) >= float(stop) else ""))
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
        ("TEG / TCG per goal (%d)" % acc.n_goals, "%s / %s" % (_n(_per(acc.exposure, acc.n_goals), "%.2f"),
         _n(_per(acc.cycling, acc.n_goals), "%.3f")), "every goal, failed and unscored included (EPG)"),
        ("TECG / TCCG per completed goal (%d)" % info["n_completed"], "%s / %s" % (
         _n(_per(acc.exposure, info["n_completed"]), "%.2f"), _n(_per(acc.cycling, info["n_completed"]), "%.3f")),
         "LLM request completed, answer returned (EPCG)"),
        ("TESG / TCSG per successful goal (%d)" % acc.n_success, "%s / %s" % (_n(acc.tesg_session, "%.2f"),
         _n(acc.tcsg_session, "%.3f")), "HeatSpan per success, failed work included (EPSG)"),
        ("TESG goals only", _n(acc.tesg_goals, "%.2f"), "goal windows only"),
        ("TCSG goals isolated / allocated", "%s / %s" % (_n(acc.tcsg_goals_isolated, "%.3f"),
                                                         _n(acc.tcsg_goals_allocated, "%.3f")), ""),
    ]
    from core.validation.thermal_account import session_unreliable
    sbad = session_unreliable(acc)
    if sbad:                                  # no session total as a number when a goal is under the floor
        keys = ("exposure", "cycling", "counted", "goals isolated", "goals allocated", "TEG", "TCG", "TECG", "TESG", "TCSG")
        rows = [(r[0], sbad) + tuple(r[2:]) if any(k in r[0] for k in keys) else r for r in rows]
    rows += [("time above %s C" % th, "%.0f s" % s, "") for th, s in sorted(acc.above_s.items())]
    rows += [("  residual cycling, %s" % k, "%.3f" % v, "") for k, v in sorted(acc.residual_by_kind.items())]
    if acc.zone_degraded_s:
        rows.append(("time with an expected zone missing", "%.0f s" % acc.zone_degraded_s, ""))
    for r in rows:
        t.add_row(*r)
    Console().print(t)
    for k, v in sorted(acc.reasons.items()):
        print("  %s: %s" % (k, v))


def _state(w, attrs):
    """Goal class in plain words: failed midway, completed (correct, wrong, no verdict)."""
    if w.kind == "goal" and not attrs.get("completed"):
        return "[yellow]failed midway[/]"
    if w.success is True:
        return "[green]correct[/]"
    if w.success is False:
        return "[red]wrong[/]"
    return "no verdict" if w.kind == "goal" else "[yellow]failed midway[/]"


def _summary(sm):
    """Session summary: duration, goals in the three classes, attempts, retries, runs, kinds, experiments."""
    from rich.console import Console
    from rich.table import Table
    print("session: recorded %.1f min, workload %s min · goals %d: %d completed (%d correct, %d wrong%s), %d failed midway"
          " · attempts %d, retries %d · runs %d" % (
              sm["recorded_s"] / 60, "n/a" if sm["workload_s"] is None else "%.1f" % (sm["workload_s"] / 60), sm["goals"],
              sm["completed"], sm["correct"], sm["wrong"], ", %d no verdict" % sm["unverdicted"] if sm["unverdicted"] else "",
              sm["failed_midway"], sm["attempts"], sm["retries"], sm["runs"]))
    from core.validation.thermal_account import exp_range
    for model, provider, ids in sm.get("models", []):
        print("model: %s · %s · experiments %s" % (model or "n/a", provider or "provider n/a", exp_range(ids)))
    if sm["kinds"]:
        t = Table(title="goal kinds", box=None, header_style="bold", pad_edge=False)
        nums = ("goals", "completed", "correct", "wrong", "failed midway", "retries")
        for h in ("task", "category", "type", "difficulty") + nums:
            t.add_column(h, justify="right" if h in nums else "left")
        for (task, cat, typ, diff), (n, c, ok, bad, rt) in sm["kinds"]:
            t.add_row(str(task or "n/a"), str(cat or ""), str(typ or ""), str(diff or ""), str(n), str(c),
                      "[green]%d[/]" % ok, "[red]%d[/]" % bad if bad else "0", "[yellow]%d[/]" % (n - c) if n - c else "0",
                      "[yellow]%d[/]" % rt if rt else "0")
        Console().print(t)


def _by_goal(acc, info, goal=None):
    from rich.console import Console
    from rich.table import Table
    from core.validation.thermal_account import window_label as ta_label
    from core.validation import thermal_account as tacc
    parent = {w.id: w.parent for w in info["windows"]}
    attrs = {w.id: w.attrs for w in info["windows"]}
    keep = None if goal is None else "goal:%s" % goal
    t = Table(title="by goal and attempt", box=None, header_style="bold", pad_edge=False)
    for h in ("window", "outcome", "start C", "peak C", "rise C", "TEG eq s", "TCG alone", "TCG allocated",
              "s >85 C", "s >92 C", "coverage", "note"):
        t.add_column(h, justify="left" if h in ("window", "outcome", "note") else "right")
    for w in acc.windows:
        if w.kind not in ("goal", "attempt") or (keep and keep not in (w.id, parent.get(w.id))):
            continue
        out = _state(w, attrs.get(w.id, {}))
        name = ta_label(w, attrs.get(w.id, {}))
        bad = tacc.unreliable(w)
        if bad:
            t.add_row(name if w.kind == "goal" else "  " + name, out, _n(w.start_c), _n(w.peak_c), "",
                      "[dim]%s[/dim]" % _n(w.exposure, "%.2f"), "[dim]%.3f[/dim]" % (w.cycling_isolated or 0),
                      "[dim]%.3f[/dim]" % (w.cycling_allocated or 0), "%.1f" % w.above_s.get("85", 0.0),
                      "%.1f" % w.above_s.get("92", 0.0), _n(w.coverage, "%.2f"), bad)
            continue
        t.add_row(name if w.kind == "goal" else "  " + name, out, _n(w.start_c), _n(w.peak_c), _n(w.rise_c),
                  _n(w.exposure, "%.2f"), "%.3f" % w.cycling_isolated, "%.3f" % w.cycling_allocated,
                  "%.1f" % w.above_s.get("85", 0.0), "%.1f" % w.above_s.get("92", 0.0), _n(w.coverage, "%.2f"), w.reason)
    Console().print(t)


def _load(conn, store, ta, tl, sid, view, catalog_path):
    """(run ids, catalog, trust results, HeatSpan Account, info) of one session."""
    ids = tl.runs_of_session(conn, sid)
    catalog = tl.load_catalog(catalog_path)
    results = tl.evaluate_all(conn, catalog, ids, exclusions=tl.load_exclusions(store)) if ids else []
    acc, info = ta.account(conn, sid, ids, view)
    return ids, catalog, results, acc, info


def _goal_page(a, store, acc, info, results, sid, header):
    """Write the goal level HTML page; returns its path."""
    from core.validation import thermal_show_html as page
    d = page.goal_data(acc, info, a.goal, results, sid)
    out = a.html or os.path.join(os.path.dirname(str(store)), "artifacts", "thermal_goal_%s.html" % a.goal)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page.render_goal(d, header, a.theme))
    return out


def _compare(a, store, conn, ta, tl):
    """--compare A B: two goals side by side (goal level), console and with --html a page. Returns the exit code."""
    import contextlib
    import io
    from rich.console import Console
    from rich.table import Table
    from core.cli.validate_thermal import platforms
    from core.validation import thermal_show_html as page
    ds, plat_all, catalog = [], {}, None
    for goal in a.compare:
        sid = ta.session_of_goal(conn, goal)
        if sid is None:
            print("goal %s: no thermal session holds it" % goal)
            return 2
        ids, catalog, results, acc, info = _load(conn, store, ta, tl, sid, a.view, a.catalog)
        with contextlib.redirect_stdout(io.StringIO()):
            plat_all.update(public_names(platforms(conn, ids, results, tl)) if ids else {})
        d = page.goal_data(acc, info, goal, results, sid)
        if d is None:
            print("goal %s has no window in session %s" % (goal, sid))
            return 2
        ds.append(d)
    header = public_line(conn, store, catalog, plat_all)
    print(header)
    print()
    for d, name in zip(ds, "AB"):
        at = d["attrs"]
        print("%s goal %s · session %s · %s · %s · %s · completed %s · verified %s" % (
            name, d["goal"], d["session"], at.get("task"), at.get("model") or "model n/a", at.get("provider") or "engine n/a",
            "yes" if at.get("completed") else "no", {True: "correct", False: "wrong", None: "not judged"}[d["g"].success]))
    print()
    t = Table(title="goal A against goal B (B / A is a plain ratio; one pair illustrates, it never ranks)", box=None,
              header_style="bold", pad_edge=False)
    for h in ("measure", "A %s" % ds[0]["goal"], "B %s" % ds[1]["goal"], "B / A"):
        t.add_column(h, justify="left" if h == "measure" else "right")
    for row in page.compare_rows(ds[0], ds[1]):
        t.add_row(*row)
    Console().print(t)
    for d, name in zip(ds, "AB"):
        print("%s baseline: %s C, %s" % (name, _n(d["baseline_c"]), d["baseline_source"]))
    if a.html is not None:
        out = a.html or os.path.join(os.path.dirname(str(store)), "artifacts",
                                     "thermal_compare_%s_%s.html" % tuple(a.compare))
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(page.render_compare(ds[0], ds[1], header, a.theme))
        print("page: %s" % out)
    return 0


def _kv(title, pairs):
    """Two column table of (name, value)."""
    from rich.console import Console
    from rich.table import Table
    t = Table(title=title, box=None, header_style="bold", pad_edge=False, show_header=False)
    t.add_column("name", justify="left")
    t.add_column("value", justify="right")
    for k, v in pairs:
        t.add_row(k, v)
    Console().print(t)


def _swings(info, g, v):
    """Table of the cycles HeatSpan counts on the goal window alone (weight > 0); their sum must equal TCG alone."""
    import heatspan
    from rich.console import Console
    from rich.table import Table
    sl = info["trace"].slice_time(g.start, g.end)
    cyc = [c for c in heatspan.rainflow(sl) if c.weight > 0]
    t = Table(title="swings counted in TCG (goal alone; HeatSpan rainflow)", box=None, header_style="bold", pad_edge=False)
    for h in ("from s", "to s", "low C", "high C", "range C", "count", "weight"):
        t.add_column(h, justify="right")
    for c in sorted(cyc, key=lambda c: sl.t[c.legs[0].i0]):
        lo, hi = min(l.lo for l in c.legs), max(l.hi for l in c.legs)
        t.add_row("%.1f" % (sl.t[c.legs[0].i0] - g.start), "%.1f" % (sl.t[c.legs[-1].i1] - g.start),
                  "%.1f" % lo, "%.1f" % hi, "%.1f" % c.range_c, "%g" % c.n, "%.3f" % c.weight)
    Console().print(t)
    total = sum(c.weight for c in cyc)
    print("sum of weights %.3f · TCG goal alone %.3f · %s" % (
        total, v.cycling_isolated, "match" if abs(total - v.cycling_isolated) <= 1e-6 else "MISMATCH"))


def _goal_trust(results, runs, session=None):
    """One line per law: its verdicts on the goal's runs only (a session law: the goal's session, B29)."""
    print("trust (laws on this goal's runs %s)" % ", ".join(map(str, sorted(runs))))
    for law, rows, err in results:
        if law.get("scope") == "session":
            # keyed by session id; without one given, the goal's runs lie in one session, so take its single row
            st = ([r[3] for r in rows or [] if str(r[0]) == str(session)] if session is not None
                  else [r[3] for r in rows or []][:1])
        else:
            st = [r[3] for r in rows or [] if r[0] in runs]
        if err:
            print("  %-28s error: %s" % (law["id"], err))
        elif st:
            print("  %-28s %s" % (law["id"], ", ".join("%s %d" % (s, st.count(s)) for s in sorted(set(map(str, st))))))


def _goal_level(a, ta, acc, info, results, sid):
    """--goal N: the goal level report only, then one line of session context. Returns the exit code."""
    print()
    if acc is None:
        print("heat cost: " + ta.MISSING)
        return 1
    gid = "goal:%s" % a.goal
    wins = {w.id: w for w in info["windows"]}
    vals = {w.id: w for w in acc.windows}
    g, v = wins.get(gid), vals.get(gid)
    if g is None or v is None:
        print("goal %s has no window in session %s" % (a.goal, sid))
        return 2
    at = g.attrs or {}
    verdict = {True: "correct", False: "wrong", None: "not judged"}[g.success]
    print("GOAL %s · %s · %s / %s · %s" % (a.goal, at.get("task"), at.get("category"), at.get("goal_type"),
                                           at.get("difficulty")))
    print("model %s · engine %s · attempts %s · completed %s · verified %s" % (
        at.get("model"), at.get("provider"), at.get("attempts"), "yes" if at.get("completed") else "no", verdict))
    br = sorted(set(info.get("breached_runs", [])) & {(w.attrs or {}).get("run_id") for w in info["windows"]
                                                     if w.kind == "attempt" and w.parent == gid})
    if br:
        print("STOP BREACHED: run %s reached its stop level" % ", ".join(map(str, br)))
    print()
    bad = ta.unreliable(v)
    if bad:
        print("thermal values of this goal: %s, below the %.0f %% floor; not shown as numbers" % (
            bad, 100 * ta.COVERAGE_FLOOR))
        print()
        _by_goal(acc, info, a.goal)
        return 0
    pair = (info.get("zv") or {}).get(gid)
    goals = sorted((w for w in info["windows"] if w.kind == "goal"), key=lambda w: w.start)
    k = [w.id for w in goals].index(gid)
    prev = goals[k - 1] if k else None
    pv = vals.get(prev.id) if prev else None
    run_s, _ = ta.goal_runs(info, gid)
    _kv("thermal signature", [
        ("length s", "%.1f" % (g.end - g.start)), ("model run s", _n(run_s)),
        ("harness wait s (guard rest or pause)", _n(None if run_s is None else g.end - g.start - run_s)), ("start C", _n(v.start_c)), ("peak C", _n(v.peak_c)),
        ("rise C", _n(v.rise_c)), ("heating rate C/s (largest 5 s rise / 5)", _n(v.heat_rate_c_s, "%.2f")),
        ("time to peak s", _n(v.time_to_peak_s)), ("time above 85 C s", _n(v.above_s.get("85"))),
        ("time above 92 C s", _n(v.above_s.get("92"))),
        ("TEG eq s (baseline %s C)" % _n(info.get("baseline_c")), _n(v.exposure, "%.2f")),
        ("TCG eq cycles, goal alone", "%.3f" % v.cycling_isolated),
        ("TCG eq cycles, allocated", "%.3f" % v.cycling_allocated),
        ("Z (baseline free)", "n/a" if not pair else "%.6f" % pair[0]),
        ("V valid s", "n/a" if not pair else "%.3f" % pair[1]),
        ("recovery fall C (60 s after)", _n(v.recovery_fall_c)), ("coverage", _n(v.coverage, "%.2f"))])
    print()
    _kv("context", [
        ("previous goal", prev.id.split(":", 1)[1] if prev else "none (first goal of the session)"),
        ("previous peak C", _n(pv.peak_c) if pv else "n/a"),
        ("previous length s", "%.1f" % (prev.end - prev.start) if prev else "n/a"),
        ("pause before this goal s", "%.1f" % (g.start - prev.end) if prev else "n/a"),
        ("loaded idle C (shown only)", _n(info.get("loaded_idle_c"))),
        ("baseline", "%s C, %s" % (_n(info.get("baseline_c")), info.get("baseline_source")))])
    print()
    if info.get("trace") is not None:
        _swings(info, g, v)
        print()
    _by_goal(acc, info, a.goal)
    print()
    runs = {w.attrs.get("run_id") for w in info["windows"] if w.kind == "attempt" and w.parent == gid and w.attrs}
    _goal_trust(results, runs - {None})
    print()
    peaks = sorted((vals[w.id].peak_c for w in goals if vals.get(w.id) and vals[w.id].peak_c is not None), reverse=True)
    sb = ta.session_unreliable(acc)
    share = lambda x, tot: "n/a" if sb or x is None or not tot else "%.1f %%" % (100.0 * x / tot)
    print("in session %s: %s of its TEG, %s of its allocated goal TCG, peak rank %s of %d goals · session TESG %s, TCSG %s" % (
        sid, share(v.exposure, acc.exposure), share(v.cycling_allocated, acc.cycling_goals_allocated),
        peaks.index(v.peak_c) + 1 if v.peak_c in peaks else "n/a", len(goals),
        sb or _n(acc.tesg_session, "%.2f"), sb or _n(acc.tcsg_session, "%.3f")))
    for n in info["notes"]:
        print("note: %s" % n)
    print("session level: alems show thermal --session %s" % sid)
    return 0


_LAST = {}          # what the last handle() computed, for the --all index (no second computation)


def _stamp(acc):
    """What produced a page: HeatSpan version and params, the law catalog hash, and a hash of the thermal code."""
    import hashlib
    import os
    from core.validation import thermal_account as ta
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    code = hashlib.sha256()
    for rel in ("core/validation/thermal_account.py", "core/validation/thermal_show_html.py", "core/cli/show_thermal.py",
                "core/cli/show_thermal_page.py", "core/validation/thermal_laws.py"):
        with open(os.path.join(root, rel), "rb") as fh:
            code.update(fh.read())
    return {"heatspan": getattr(acc, "version", None), "params": (getattr(acc, "params_hash", "") or "")[:16],
            "yaml": ta._laws_yaml()[1], "code": code.hexdigest()[:12]}


def _range(text):
    """'A-B' or 'A' into (A, B)."""
    lo, _, hi = str(text).partition("-")
    return int(lo), int(hi or lo)


def _goal_pages(page, out, r, header, theme, sid):
    """One page per goal of a session from what handle() computed (no second accounting); returns the count."""
    import os
    acc, info, n = r.get("acc"), r.get("info") or {}, 0
    if acc is None:
        return 0
    for w in info.get("windows", []):
        if w.kind != "goal":
            continue
        gid = w.id.split(":", 1)[1]
        d = page.goal_data(acc, info, gid, r.get("results") or [], sid)
        if d is not None:
            with open(os.path.join(out, "thermal_goal_%s.html" % gid), "w", encoding="utf-8") as fh:
                fh.write(page.render_goal(d, header, theme))
            n += 1
    return n


def _aggregate(stored, header):
    """board.json totals over every stored session row (this run and earlier ones)."""
    tot = [v["totals"] for v in stored.values()]
    agg = {"header": header, "machines": sorted({m for t in tot for m in t.get("machines") or []}), "sessions": len(tot)}
    for f in ("goals", "completed", "correct", "failed_midway", "retries", "sessions_with_failed_check"):
        agg[f] = sum(t.get(f) or 0 for t in tot)
    agg["checks_failed"] = {}                      # check label -> sessions where it failed (each session once)
    for t in tot:
        for k, v in (t.get("checks_failed") or {}).items():
            agg["checks_failed"][k] = agg["checks_failed"].get(k, 0) + v
    peaks = [t["peak_c"] for t in tot if t.get("peak_c") is not None]
    agg["peak_c"] = max(peaks) if peaks else None
    return agg


def _board(a):
    """--all --sessions A-B --out DIR: writes pages for those sessions only (one per session, one per goal), then
    index.html and board.json from every stored session row. Sessions built under other rules (stamp) are listed,
    never rebuilt on their own. Returns the exit code."""
    import contextlib
    import io
    import json
    import os
    from core.cli import cmd_validate as cv
    from core.validation import thermal_laws as tl
    from core.validation import thermal_show_html as page
    if not a.out or not a.sessions:
        print("--all needs --sessions A-B and --out DIR; only that range is written")
        return 2
    lo, hi = _range(a.sessions)
    os.makedirs(a.out, exist_ok=True)
    store = cv._store(a.store)
    conn = tl.open_ro(store)
    catalog = tl.load_catalog(a.catalog)
    bpath = os.path.join(a.out, "board.json")
    old = json.load(open(bpath)) if os.path.exists(bpath) else {}
    stored = old.get("session_rows") if isinstance(old.get("session_rows"), dict) else {}
    sids = [r[0] for r in conn.execute("SELECT session_id FROM te_session WHERE start_ns IS NOT NULL AND (end_ns IS NOT NULL "
                                       "OR status = 'aborted') AND session_id BETWEEN ? AND ? ORDER BY session_id", (lo, hi))]
    stamp, header = None, old.get("header", "")
    for sid in sids:
        if not tl.runs_of_session(conn, sid):        # gap sessions between batches have no runs: no page
            continue
        name = "thermal_session_%s.html" % sid
        sub = ["--session", str(sid), "--store", store, "--html", os.path.join(a.out, name), "--theme", a.theme,
               "--goal-links"] + (["--heatguard", a.heatguard] if a.heatguard else []) + (
               ["--store-name", a.store_name] if a.store_name else []) + (["--machine-name", a.machine_name] if a.machine_name else [])
        with contextlib.redirect_stdout(io.StringIO()):   # the console stays quiet; one page per session
            handle(sub)
        r = dict(_LAST, page=name)
        header = public_line(conn, store, catalog, r.get("plat") or {})
        n = _goal_pages(page, a.out, r, header, a.theme, sid)
        stamp = _stamp(r.get("acc"))
        stored[str(sid)] = {"stamp": stamp, "cells": [str(c) for c in page._index_row(r, tl)],
                            "totals": page.board_totals([r], tl, header), "profile": page.profile(r.get("info"))}
        print("session %s: %s, %d goal pages" % (sid, name, n))
    keys = sorted(stored, key=int)
    if stamp is not None:
        stale = [k for k in keys if stored[k]["stamp"] != stamp]
        if stale:
            print("WARNING: %d sessions were built under other rules (%s to %s); current %s. Rebuild with --sessions."
                  % (len(stale), stale[0], stale[-1], stamp))
    with open(os.path.join(a.out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page.render_index([stored[k]["cells"] for k in keys], tl, a.theme, header,
                                   profiles=[(k, stored[k].get("profile")) for k in keys]))
    with open(bpath, "w", encoding="utf-8") as fh:   # totals for --board, plus every session row and its stamp
        json.dump(dict(_aggregate(stored, header), session_rows=stored), fh, indent=1)
    print("index: %s (%d sessions, %d written now)" % (os.path.join(a.out, "index.html"), len(keys), len(sids)))
    return 0


def _leaderboard(a):
    """--board DIR: index.html over the machine folders in DIR (each made by --all, with its board.json)."""
    import glob
    import json
    import os
    from core.validation import thermal_show_html as page
    entries = []
    for path in sorted(glob.glob(os.path.join(a.board, "*", "board.json"))):
        with open(path) as fh:
            entries.append((os.path.basename(os.path.dirname(path)), json.load(fh)))
    if not entries:
        print("no machine folders with board.json in %s (run --all --out <folder> on each machine)" % a.board)
        return 2
    with open(os.path.join(a.board, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page.render_board(entries, a.theme))
    print("leaderboard: %s (%d machines)" % (os.path.join(a.board, "index.html"), len(entries)))
    return 0


def handle(argv):
    """Entry from cmd_show: returns the exit code."""
    from core.cli import cmd_validate as cv
    from core.cli.validate_thermal import heatguard_levels, run_windows
    from core.validation import thermal_account as ta
    from core.validation import thermal_laws as tl
    a = _args(argv)
    _PUBLIC.update(store=a.store_name, machine=a.machine_name)
    if a.all:
        return _board(a)
    if a.board:
        return _leaderboard(a)
    store = cv._store(a.store)
    conn = tl.open_ro(store)
    if a.compare:
        return _compare(a, store, conn, ta, tl)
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
    from core.cli.validate_thermal import platforms
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):            # platform lines print after the store line
        plat = public_names(platforms(conn, ids, results, tl)) if ids else {}
    first = public_line(conn, store, catalog, plat)
    print("%s · session %s · runs %s" % (first, sid, "%d to %d (%d)" % (min(ids), max(ids), len(ids)) if ids else "none"))
    print(buf.getvalue(), end="")
    if acc is not None:
     print("HeatSpan %s · params %s · %s" % (acc.version, acc.params_hash[:16],
          ", ".join("%s %s" % kv for kv in sorted(acc.methods.items()))))
    print("baseline: %s (%s)" % (_n(info["baseline_c"]), info["baseline_source"]))
    print("zones %s" % ",".join(map(str, info["zones"])))
    info["breached_runs"] = sorted(k for law, rws, err in results if law["id"] == "peak_below_stop"
                                   for k, l, r, st, *_ in rws or [] if str(st).lower() == "fail")
    if a.goal is not None:
        rc = _goal_level(a, ta, acc, info, results, sid)
        if a.html is not None and acc is not None and rc == 0:
            print("page: %s" % _goal_page(a, store, acc, info, results, sid, public_line(conn, store, catalog, plat)))
        return rc
    hg = heatguard_levels(results, a.heatguard, tl, rw) if a.heatguard else None
    print()
    if info.get("summary"):
        _summary(info["summary"])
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
    _LAST.clear()
    _LAST.update(session=sid, acc=acc, info=info, plat=plat, results=results + acc_rows, runs=ids)
    for n in info["notes"]:
        print("note: %s" % n)
    print("not recorded: room temperature, fan speed, component temperatures"
          + ("" if a.heatguard else ", heatguard files (no --heatguard given)"))
    if a.export and acc is not None:
        print("export: " + ta.export(info, a.export))
        print("goals: " + ta.goals_csv(acc, info, a.export, sid))
    if a.html is not None:
        from core.cli.show_thermal_page import write_page
        print("page: %s" % write_page(a, store, catalog, sid, acc, info, ids, results + acc_rows, rw, hg, tl, plat,
                                      public_line(conn, store, catalog, plat)))
    return 0
