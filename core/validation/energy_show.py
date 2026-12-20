"""
core/validation/energy_show.py: the energy of one goal (all its attempts and runs), with law verdicts.

Model only: every value is read from the store (goal_execution, goal_attempt, runs, run_boundary_reads,
run_energy_parts, energy_domains, idle_baselines, idle_baseline_domains, energy_attribution,
orchestration_events, tool_failure_events). The view only subtracts counter reads at two marks, sums rail
readings inside a window, and multiplies idle power by a window. A missing value carries the reason.
Meters come from energy_domains, so every platform shows its own meters. Rendering lives in
energy_show_console.py and energy_show_html.py; render_console and render_html below delegate to them.

Author: Deepak Panigrahy
Date: 2026-11-30
Version: 3.1.0
"""
import sqlite3

from core.validation import energy_laws as el

# Run windows by the marks that bound them (boundary reads are taken at before, t0, t1, after)
WINDOWS = (("pre", "before", "t0"), ("task", "t0", "t1"), ("post", "t1", "after"))
# Phases: (label, energy column, time column); "between phases" has no time column of its own
PHASES = (("planning", "planning_energy_uj", "planning_time_ms"), ("execution", "execution_energy_uj", "execution_time_ms"),
          ("synthesis", "synthesis_energy_uj", "synthesis_time_ms"), ("between phases", "inter_phase_energy_uj", None))
GPU_PHASES = (("planning", "gpu_phase_planning_uj"), ("execution", "gpu_phase_execution_uj"),
              ("synthesis", "gpu_phase_synthesis_uj"), ("between phases", "gpu_phase_inter_uj"))
# Meter order in tables: the package first, summed parts next, views (never summed) last
ROLE_ORDER = (None, "cpu", "gpu", "memory", "other", "view")
SUMMED_ROLES = ("cpu", "gpu", "memory", "other")
# Reasons shown instead of an empty cell
WHY_PARTS = "not recorded (run before energy_parts_v1)"
WHY_READS = "not recorded (run before boundary reads)"
# Goal table rows: (label, kind, key); kind "run" reads a runs column, "part" a task window part
BASIS = (("package total", "run", "pkg_energy_uj"), ("package dynamic", "run", "dynamic_energy_uj"),
         ("CPU total", "part", ("cpu", "gross_uj")), ("CPU dynamic", "part", ("cpu", "dynamic_uj")),
         ("  this process (attributed)", "run", "attributed_energy_uj"),
         ("GPU total", "part", ("gpu", "gross_uj")), ("GPU dynamic", "part", ("gpu", "dynamic_uj")),
         ("rest of SoC total", "part", ("soc_rest", "gross_uj")), ("rest of SoC dynamic", "part", ("soc_rest", "dynamic_uj")),
         ("GPU total, driver view (DCGM)", "run", "gpu_total_energy_uj"))


def _wall_names():
    """Wall meter names from the standard config; DC_INPUT when the config cannot be read."""
    try:
        from core.attribution.task_energy import wall_names
        return set(wall_names()) or {"DC_INPUT"}
    except (ImportError, OSError, ValueError) as exc:     # DC-3: a missing config is reported, not hidden
        import logging
        logging.getLogger(__name__).debug("energy_show: wall names default (%s)", exc)
        return {"DC_INPUT"}


WALL_NAMES = _wall_names()


# ---------------------------------------------------------------- small helpers shared by both renderers

def _rows(conn, sql, args=()):
    """Rows as dicts; a store without the table gives [] (older stores lack newer tables)."""
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    except sqlite3.Error:
        return []
    finally:
        conn.row_factory = None               # the law evaluator expects plain tuples on the same connection


def _one(conn, sql, args=()):
    """The first row as a dict, {} when there is none."""
    r = _rows(conn, sql, args)
    return r[0] if r else {}


def J(v, d=2):
    """Microjoules in the unit that keeps the digits: J, mJ or µJ (never a misleading 0.00 J); '–' when unknown."""
    if v is None:
        return "–"
    a = abs(v)
    if a == 0:
        return "0 J"
    if a >= 1e6:
        return "%.*f J" % (d, v / 1e6)
    return ("%.*f mJ" % (d, v / 1e3)) if a >= 1e3 else ("%.0f µJ" % v)


def _ms(v):
    """Milliseconds in ms or s for phase labels."""
    if v is None:
        return ""
    if v < 10:
        return "%.2f ms" % v
    return ("%.0f ms" % v) if v < 1000 else ("%.1f s" % (v / 1000))


def _per(v, n):
    """Per unit value (per token); unknown when either side is unknown or zero."""
    return None if v is None or not n else v / n


def _sum_vals(vals):
    """Sum, unknown when any part is unknown (an unknown attempt makes the goal unknown)."""
    return None if not vals or any(v is None for v in vals) else sum(vals)


def _phase_items(r):
    """Phase bars labelled with the phase's time, so energy reads against duration."""
    return [("%s %s" % (n, _ms(r.get(t)) if t else ""), r.get(c), False) for n, c, t in PHASES]


def _law_mark(law, rows, err, exclusions):
    """(law, mark, note, css class) of one law: ✓ holds, ✗ fails, · not checked here (with why)."""
    if err or not rows:
        return law, "·", "not applicable here", ""
    mark, ok, nb, un, note = el.summary(law, rows)
    if nb:
        return law, mark, note, "bad"
    if any(r[3] == el.EXCLUDED for r in rows):
        reason = next((rs for _, laws, rs in exclusions if law["id"] in laws), "")
        return law, "·", "excluded: %s" % reason, ""
    # A law that cannot hold for some runs says why in the catalog (not_applicable); otherwise data is missing
    return law, (mark if ok else "·"), ("" if ok else law.get("not_applicable") or "not measured"), ""


def _law_marks(laws, exclusions=()):
    """([(law, mark, note, css class)], failing rows) of a set of laws."""
    marks = [_law_mark(law, rows, err, exclusions) for law, rows, err in laws]
    bad = sum(el.summary(law, rows)[2] for law, rows, err in laws if rows and not err)
    return marks, bad


def _verdict(laws, exclusions=()):
    """(css class, text): red when any row fails, amber when some law could not be checked, green otherwise."""
    marks, bad = _law_marks(laws, exclusions)
    na = sum(1 for _, mark, _, _ in marks if mark == "·")
    if bad:
        return "bad", "%d FAIL" % bad
    if na:
        return "warn", "%d HOLD · %d NOT CHECKED" % (len(marks) - na, na)
    return "ok", "ALL HOLD"


# ---------------------------------------------------------------- meters of one run

def _boundary_reads(conn, run_id):
    """({domain: {mark: value}}, {mark: wall ns}) from the run's counter reads."""
    reads, marks = {}, {}
    for x in _rows(conn, "SELECT mark, domain_id, value_uj, mark_wall_ns FROM run_boundary_reads WHERE run_id = ?", (run_id,)):
        reads.setdefault(x["domain_id"], {})[x["mark"]] = x["value_uj"]
        marks[x["mark"]] = x["mark_wall_ns"] or marks.get(x["mark"])     # one stamp per mark: all meters read together
    return reads, {k: v for k, v in marks.items() if v}


def _overlap_share(end, interval, a, b):
    """Share (0 to 1) of a reading's interval (end - interval, end] that falls inside the window [a, b)."""
    inside = min(end, b) - max(end - interval, a)
    return max(0.0, inside / interval)


def _add(sums, dom, window, energy):
    """Add energy to sums[dom][window]; a zero share adds nothing (no empty window appears)."""
    if energy:
        per = sums.setdefault(dom, {})
        per[window] = per.get(window, 0) + energy


def _rail_sums(conn, run_id, marks):
    """{domain: {window: energy}} for sampled meters (rails): each reading shared by interval overlap."""
    sums = {}
    if not marks:
        return sums                           # without marks there is no window to sum into
    rows = _rows(conn, "SELECT d.domain_id, s.timestamp_ns, s.interval_ns, d.energy_uj FROM energy_samples_v2 s "
                       "JOIN energy_sample_domains d ON d.sample_id = s.sample_id WHERE s.run_id = ? AND s.interval_ns > 0 "
                       "AND d.energy_uj IS NOT NULL AND d.domain_id IN "
                       "(SELECT domain_id FROM energy_domains WHERE is_cumulative = 0)", (run_id,))
    spans = [(w, marks[a], marks[b]) for w, a, b in WINDOWS if a in marks and b in marks]
    # A reader stall gives one reading a long interval; sharing it by overlap keeps task energy in the task window
    for x, (w, a, b) in ((x, sp) for x in rows for sp in spans):
        _add(sums, x["domain_id"], w, x["energy_uj"] * _overlap_share(x["timestamp_ns"], x["interval_ns"], a, b))
    return sums


def _gross(dom, reads, rails):
    """{window: gross} of one meter: counter difference when read at both marks, else its summed readings."""
    r = reads.get(dom, {})
    return {w: (r[b] - r[a]) if a in r and b in r else rails.get(dom, {}).get(w) for w, a, b in WINDOWS}


def _idle_values(baseline, task_ns):
    """(idle W used, idle energy over the task) from one meter's baseline row: max(0, mean − 2σ)."""
    if not baseline:
        return None, None
    w = max(0.0, baseline["power_watts"] - 2 * (baseline["std_watts"] or 0))
    return w, (w * task_ns / 1e3 if task_ns else None)          # W × ns / 1e3 = µJ


def _source(dom, reads, rails):
    """Where a meter's numbers come from, shown beside it."""
    if dom in reads:
        return "counter reads"
    return "sum of readings" if dom in rails else "idle only"


def _meter(dom, run, ctx):
    """One meter's row: role, meaning, gross per window, idle power, task idle, task dynamic, source."""
    did = dom["domain_id"]
    gross = _gross(did, ctx["reads"], ctx["rails"])
    source = _source(did, ctx["reads"], ctx["rails"])
    if dom["name"] == "GPU_DCGM" and gross["task"] is None and run.get("gpu_total_energy_uj") is not None:
        gross["task"], source = run["gpu_total_energy_uj"], "run columns (sampled)"     # DCGM is sampled, stored per run
    base = ctx["idle"].get(did)
    idle_w, idle_task = _idle_values(base, ctx["task_ns"])
    dyn = gross["task"] - idle_task if gross["task"] is not None and idle_task is not None else None
    return {"id": did, "name": dom["name"], "role": dom["split_role"], "cumulative": dom["is_cumulative"],
            "meaning": dom.get("description") or "", "source": source, "gross": gross, "idle_w": idle_w,
            "idle_mean_w": base and base["power_watts"], "idle_std_w": base and base["std_watts"],
            "idle_task": idle_task, "dynamic": dyn}


def _meters(conn, run, domains):
    """(meters of this machine sorted package, parts, views; {window: ns})."""
    reads, marks = _boundary_reads(conn, run["run_id"])
    idle = {x["domain_id"]: x for x in _rows(conn, "SELECT domain_id, power_watts, std_watts FROM idle_baseline_domains "
                                                   "WHERE baseline_id = ?", (run.get("baseline_id"),))}
    win_ns = {w: (marks[b] - marks[a]) if a in marks and b in marks else None for w, a, b in WINDOWS}
    ctx = {"reads": reads, "idle": idle, "rails": _rail_sums(conn, run["run_id"], marks),
           "task_ns": win_ns.get("task") or run.get("task_duration_ns")}
    present = [d for d in domains if d["domain_id"] in reads or d["domain_id"] in idle or d["domain_id"] in ctx["rails"]]
    out = [_meter(d, run, ctx) for d in present]
    out.sort(key=lambda m: (ROLE_ORDER.index(m["role"]) if m["role"] in ROLE_ORDER else 5, m["id"]))
    return out, win_ns


def _part_from_meters(R, part, field):
    """A task window part from the meters' counter reads (runs older than run_energy_parts), as energy_parts_v1:
    a role's summed meters; rest of SoC = package − every summed part."""
    pick = (lambda x: x["gross"]["task"]) if field == "gross_uj" else (lambda x: x["dynamic"])
    summed = [x for x in R["meters"] if x["role"] in SUMMED_ROLES and x["cumulative"]]
    if part != "soc_rest":
        return _sum_vals([pick(x) for x in summed if x["role"] == part])
    pkg = next((x for x in R["meters"] if x["name"] == "PACKAGE"), None)
    vals = [pick(x) for x in summed]
    if pkg is None or pick(pkg) is None or any(v is None for v in vals):
        return None
    return pick(pkg) - sum(vals)


def _part(R, part, field):
    """A task window part: the stored row (energy_parts_v1) when present, else derived from counter reads."""
    row = R["parts"].get(("task", part))
    return row[field] if row is not None else _part_from_meters(R, part, field)


# ---------------------------------------------------------------- one run

def _split(r, ea):
    """(split dynamic, base): attributed + unattributed, and whether it shared the CPU meters or the package."""
    att, un = r.get("attributed_energy_uj"), ea.get("unattributed_energy_uj")
    split = att + un if att is not None and un is not None else None
    if split is None or r.get("dynamic_energy_uj") is None:
        return split, "unknown"
    # a split equal to package dynamic can only come from the old rule (it charged GPU energy to processes)
    return split, ("package (run before the CPU split)" if abs(split - r["dynamic_energy_uj"]) <= 1 else "CPU meters")


def _gpu(R, ea):
    """GPU of the task window: total, dynamic, idle, and per phase when batch 2 has stored it."""
    gpu = {"total": _part(R, "gpu", "gross_uj"), "dynamic": _part(R, "gpu", "dynamic_uj"),
           "phases": [(n, ea.get(c)) for n, c in GPU_PHASES]}
    gpu["idle"] = gpu["total"] - gpu["dynamic"] if gpu["total"] is not None and gpu["dynamic"] is not None else None
    return gpu


def _cost(r, meters):
    """What this run cost: SoC and wall, gross and dynamic, tokens; wall from the stored fields or its readings."""
    wall_g, wall_d, src = r.get("wall_energy_uj"), r.get("wall_dynamic_uj"), "stored (task_energy_v1)"
    wm = next((x for x in meters if x["name"] in WALL_NAMES), None)
    if wall_g is None and wm is not None:
        wall_g, wall_d, src = wm["gross"]["task"], wm["dynamic"], "%s readings" % wm["name"]
    return {"soc": r.get("pkg_energy_uj"), "soc_dyn": r.get("dynamic_energy_uj"), "wall": wall_g, "wall_dyn": wall_d,
            "wall_src": src if wall_g is not None else "no wall readings stored for this run",
            "tokens": r.get("completion_tokens")}


def _run_facts(conn, run_id, r):
    """Tools, recorded tool failure reasons and the baseline row of one run."""
    tools = _one(conn, "SELECT COUNT(*) calls, SUM(tool_success = 1) ok, SUM(tool_success = 0) failed "
                       "FROM orchestration_events WHERE run_id = ? AND event_type = 'tool_call'", (run_id,))
    tfe = _one(conn, "SELECT COUNT(*) n FROM tool_failure_events WHERE run_id = ?", (run_id,)).get("n")
    bl = _one(conn, "SELECT baseline_id, timestamp FROM idle_baselines WHERE baseline_id = ?", (r.get("baseline_id"),))
    return tools, tfe, bl


TRAFFIC_KEYS = ("rd", "wr", "cp")


def _task_window(conn, run_id):
    """(t0, t1) wall ns of the task window, or None when a mark is missing."""
    # one row per meter at each mark; the earliest read of a mark is when the mark was taken
    m = {x["mark"]: x["ns"] for x in _rows(conn, "SELECT mark, MIN(mark_wall_ns) ns FROM run_boundary_reads "
                                                 "WHERE run_id = ? GROUP BY mark", (run_id,))}
    return (m["t0"], m["t1"]) if "t0" in m and "t1" in m else None


def _span_share(start, end, a, b):
    """Part of the sample span [start, end) that lies inside [a, b)."""
    if end <= start:
        return 0.0
    return max(0, min(end, b) - max(start, a)) / float(end - start)


def _add_traffic(s, x, f):
    """Add the share f of one sample to scope sums s; NULL columns leave the sum unknown."""
    for k in TRAFFIC_KEYS:
        if x[k] is not None:
            s[k] = (s[k] or 0.0) + x[k] * f


def _traffic_task(conn, run_id, out_tokens):
    """GPU memory traffic per scope over the task window, with read rate and read per output token.

    Each sample is shared by its overlap with [t0, t1), as rail readings are, so harness time
    before t0 and after t1 is never booked to the task. Scopes overlap: never added together.
    """
    win = _task_window(conn, run_id)
    if not win:
        return []                             # no task window, no task traffic
    rows = _rows(conn, "SELECT measurement_scope scope, t_start_ns, t_end_ns, all_read_miss_bytes rd, "
                       "all_write_bytes wr, copy_bytes cp FROM energy_validation_gpu_mem_traffic_samples "
                       "WHERE run_id = ? AND t_end_ns > t_start_ns", (run_id,))
    out = {}
    for x in rows:
        s = out.setdefault(x["scope"], {"scope": x["scope"], "rd": None, "wr": None, "cp": None})
        _add_traffic(s, x, _span_share(x["t_start_ns"], x["t_end_ns"], *win))
    secs = (win[1] - win[0]) / 1e9
    for s in out.values():
        s["gbs"] = s["rd"] / 1e9 / secs if s["rd"] is not None and secs > 0 else None
        s["gb_per_tok"] = s["rd"] / 1e9 / out_tokens if s["rd"] is not None and out_tokens else None
    return list(out.values())


def traffic_text(x):
    """One scope of task window traffic in one line, shared by console and HTML."""
    def v(n, fmt):
        return "not recorded" if n is None else fmt(n)
    return "%s, task window: read %s · write %s · copy %s · read rate %s · read per output token %s" % (
        x["scope"] or "run", v(x["rd"], size), v(x["wr"], size), v(x["cp"], size),
        v(x.get("gbs"), lambda n: "%.1f GB/s" % n), v(x.get("gb_per_tok"), lambda n: "%.2f GB" % n))


def _context(conn, r):
    """What ran: experiment (provider, model, site, task), serving engine summary, GPU memory traffic per scope."""
    rid = r["run_id"]
    exp = _one(conn, "SELECT provider, model_name, execution_site, task_name FROM experiments WHERE exp_id = ?", (r.get("exp_id"),))
    serving = _one(conn, "SELECT MAX(engine_type) engine, AVG(tokens_per_second) tps, AVG(ttft_ms) ttft_ms, "
                         "MAX(kv_occupancy_fraction) kv_max, MAX(queue_active) active_max, MAX(queue_waiting) queue_max, COUNT(*) n "
                         "FROM serving_runtime_snapshots WHERE run_id = ?", (rid,))
    traffic = _one(conn, "SELECT status, reason FROM energy_validation_gpu_mem_traffic_runs WHERE run_id = ?", (rid,))
    # one row per measurement scope: scopes overlap, so they are shown side by side, never added
    scopes = _traffic_task(conn, rid, r.get("completion_tokens"))
    return {"exp": exp, "serving": serving if serving.get("n") else {}, "traffic": traffic, "scopes": scopes}


# Serving fields: (label, key, format, scale). A field no snapshot carried is
# NULL in the store and prints "not recorded", never 0 (MIC-1).
SERVING_FIELDS = (("tok/s", "tps", "%.1f", 1), ("TTFT ms", "ttft_ms", "%.0f", 1),
                  ("KV max %", "kv_max", "%.2f", 100), ("queue active max", "active_max", "%d", 1),
                  ("queue waiting max", "queue_max", "%d", 1))


def serving_text(sv):
    """One line serving summary shared by console and HTML; unknown stays unknown."""
    # engine_type names the engine; engine_name carries the provider label
    out = [str(sv.get("engine") or "engine not recorded")]
    for label, key, fmt, scale in SERVING_FIELDS:
        v = sv.get(key)
        out.append("%s %s" % (label, "not recorded" if v is None else fmt % (v * scale)))
    return " · ".join(out)


def llm_calls(r):
    """The LLM call count, or that the store has none for this run."""
    n = r.get("llm_calls")
    return "LLM calls not recorded" if n is None else "%d LLM call(s)" % n


def missing(R):
    """What this store did not record for the run, named once instead of a placeholder in every panel."""
    out = [] if any(v is not None for _, v in R["gpu"]["phases"]) else ["GPU energy by phase"]
    return out + ["LLM window (orchestration)"] + ([] if R["parts"] else ["energy parts (run before energy_parts_v1)"])


def size(n):
    """Bytes in a readable unit (B, kB, MB, GB, TB)."""
    if n is None:
        return "–"
    unit = next((u for u, k in (("TB", 4), ("GB", 3), ("MB", 2), ("kB", 1)) if abs(n) >= 1000 ** k), "B")
    k = {"TB": 4, "GB": 3, "MB": 2, "kB": 1, "B": 0}[unit]
    return "%.2f %s" % (n / 1000.0 ** k, unit)


# ---------------------------------------------------------------- LLM calls (show v3)

# Sampled meters shared by overlap with each call window, as the rails are over the task window
CALL_METERS = (("package", "PACKAGE"), ("gpu", "GPU"), ("wall", "DC_INPUT"))
CALL_HEADS = ("step", "status", "in tok", "out tok", "time", "TTFT", "tok/s", "package", "GPU", "wall",
              "package per out tok", "GPU read")


def _call_samples(conn, run_id):
    """{meter name: [(start_ns, end_ns, uJ)]} of the sampled meters used per call."""
    names = tuple(n for _, n in CALL_METERS)
    rows = _rows(conn, "SELECT e.name, s.timestamp_ns t, s.interval_ns i, d.energy_uj uj FROM energy_samples_v2 s "
                       "JOIN energy_sample_domains d ON d.sample_id = s.sample_id "
                       "JOIN energy_domains e ON e.domain_id = d.domain_id WHERE s.run_id = ? AND s.interval_ns > 0 "
                       "AND d.energy_uj IS NOT NULL AND e.name IN (?, ?, ?)", (run_id,) + names)
    out = {}
    for x in rows:
        # same reading convention as _rail_sums: timestamp_ns closes the interval
        out.setdefault(x["name"], []).append((x["t"] - x["i"], x["t"], x["uj"]))
    return out


def _call_traffic(conn, run_id):
    """[(start_ns, end_ns, read bytes)] of the GPU traffic samples; None when the store has no traffic table."""
    try:
        rows = _rows(conn, "SELECT t_start_ns s, t_end_ns e, all_read_miss_bytes rd FROM energy_validation_gpu_mem_traffic_samples "
                           "WHERE run_id = ? AND t_end_ns > t_start_ns AND all_read_miss_bytes IS NOT NULL", (run_id,))
    except Exception as exc:                  # a platform without traffic: unknown, not zero
        __import__("logging").getLogger(__name__).info("LLM calls: no traffic table: %s", exc)
        return None
    return [(x["s"], x["e"], x["rd"]) for x in rows]


def _window_sum(spans, a, b):
    """Sum of span values by the share of each span inside [a, b); None without spans."""
    if not spans:
        return None
    return sum(v * _span_share(s, e, a, b) for s, e, v in spans)


def _fill_call(c, meters, traffic):
    """Energy per meter, package energy per output token and GPU read bytes of one call window."""
    a, b = c["a"], c["b"]
    known = a is not None and b is not None and b > a   # a failed call has no last token: its window is unknown
    for key, name in CALL_METERS:
        c[key] = _window_sum(meters.get(name), a, b) if known else None
    c["read"] = _window_sum(traffic, a, b) if known else None
    out = c.get("completion_tokens")
    c["uj_per_tok"] = c["package"] / out if c["package"] is not None and out else None
    c["dur_ms"] = (b - a) / 1e6 if known else None


def _llm_calls(conn, run_id):
    """One row per LLM call of the run, in time order: tokens, timing, energy and GPU read traffic in its window."""
    calls = _rows(conn, "SELECT step_index, status, prompt_tokens, completion_tokens, ttft_ms, token_throughput, "
                        "request_start_ns a, last_token_time_ns b FROM llm_interactions WHERE run_id = ? "
                        "ORDER BY request_start_ns, interaction_id", (run_id,))
    if not calls:
        return []
    meters, traffic = _call_samples(conn, run_id), _call_traffic(conn, run_id)
    for c in calls:
        _fill_call(c, meters, traffic)
    return calls


def call_cells(c):
    """Display cells of one LLM call, shared by console and HTML; an unknown value says so."""
    def f(v, fn):
        return "not recorded" if v is None else fn(v)
    return [f(c.get("step_index"), str), f(c.get("status"), str), f(c.get("prompt_tokens"), str),
            f(c.get("completion_tokens"), str), f(c.get("dur_ms"), _ms), f(c.get("ttft_ms"), _ms),
            f(c.get("token_throughput"), lambda v: "%.1f" % v), f(c.get("package"), J), f(c.get("gpu"), J),
            f(c.get("wall"), J), f(c.get("uj_per_tok"), J), f(c.get("read"), size)]


def _run(conn, run_id, catalog, domains, exclusions):
    """Everything shown for one run, or None when the run is not in this store."""
    r = _one(conn, "SELECT * FROM runs WHERE run_id = ?", (run_id,))
    if not r:
        return None
    meters, win_ns = _meters(conn, r, domains)
    parts = {(x["window_name"], x["part"]): x for x in _rows(
        conn, "SELECT window_name, part, gross_uj, idle_uj, dynamic_uj FROM run_energy_parts WHERE run_id = ?", (run_id,))}
    ea = _one(conn, "SELECT * FROM energy_attribution WHERE run_id = ?", (run_id,))
    split, base = _split(r, ea)
    tools, tfe, bl = _run_facts(conn, run_id, r)
    # run scope laws only (R run, P parts, T time, W wall); goal laws are evaluated once per goal
    laws = [x for x in el.evaluate_all(conn, catalog, [run_id], exclusions=exclusions) if x[0]["id"][0] in "RPTW"]
    R = {"run": r, "meters": meters, "win_ns": win_ns, "parts": parts, "ea": ea, "split": split, "split_base": base,
         "tools": tools, "tool_failures_recorded": tfe, "baseline": bl, "laws": laws, "cost": _cost(r, meters)}
    R["gpu"] = _gpu(R, ea)
    R["context"] = _context(conn, r)
    R["calls"] = _llm_calls(conn, run_id)
    return R


# ---------------------------------------------------------------- machine events (stale baselines)

def load_events(store, path=None):
    """Machine events (config/machine_events.yaml) for the machine of this store; a baseline before one is flagged."""
    import os
    from pathlib import Path
    import yaml
    path = path or Path(__file__).resolve().parents[2] / "config" / "machine_events.yaml"
    if not os.path.isfile(str(path)):
        return []
    with open(path, encoding="utf-8") as fh:
        ev = (yaml.safe_load(fh) or {}).get("events") or []
    # the machine is the folder in the store path: /mnt/alems-data/<host>/...
    return [e for e in ev if not e.get("host") or ("/%s/" % e["host"]) in str(store)]


def _parse_local(text, fmt):
    """Seconds since 1970 of local time text in one format; None when it does not match."""
    import datetime
    import time as _t
    try:
        return _t.mktime(datetime.datetime.strptime(str(text)[:19], fmt).timetuple())
    except ValueError:
        return None                           # not this format: the caller tries the next one


def _epoch_from_text(text):
    """Seconds since 1970 from local time text in one of the store's formats; None when unreadable."""
    tried = (_parse_local(text, f) for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"))
    return next((t for t in tried if t is not None), None)


def _epoch(text):
    """Seconds since 1970 from an epoch number or local time text; None when unknown."""
    if text is None:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return _epoch_from_text(text)


def _baseline_time(bl):
    """When the baseline was measured: its timestamp, else the epoch inside its id (baseline_<epoch>_<n>)."""
    t = _epoch(bl.get("timestamp"))
    if t is not None or not bl.get("baseline_id"):
        return t
    digits = [x for x in str(bl["baseline_id"]).split("_") if x.isdigit() and len(x) >= 9]
    return float(digits[0]) if digits else None


def _baseline_flag(bl, events):
    """Text when the baseline was measured before a machine event that changes idle power, else ''."""
    t = _baseline_time(bl)
    if t is None:
        return ""
    late = [e for e in events if (_epoch(e.get("at")) or 0) > t]
    return ("measured before: %s (%s); idle may be wrong" % (late[-1]["what"], late[-1]["at"])) if late else ""


# ---------------------------------------------------------------- the goal

def _select(conn, goal_id, run_id):
    """(goal row, attempts): the given goal, the goal of the given run, or the newest goal."""
    if goal_id is None and run_id is not None:
        goal_id = _one(conn, "SELECT goal_id FROM v_goal_attempt WHERE run_id = ?", (run_id,)).get("goal_id")
    if goal_id is None and run_id is None:
        goal_id = _one(conn, "SELECT MAX(goal_id) g FROM goal_execution").get("g")
    goal = _one(conn, "SELECT * FROM goal_execution WHERE goal_id = ?", (goal_id,)) if goal_id is not None else {}
    attempts = _rows(conn, "SELECT * FROM v_goal_attempt WHERE goal_id = ? ORDER BY attempt_number", (goal_id,)) if goal else []
    if not attempts and run_id is not None:  # a run outside any goal is shown alone
        attempts = [{"attempt_number": None, "run_id": run_id, "outcome": "", "is_winning": None, "energy_uj": None}]
    return goal, attempts


def _value(R, kind, key):
    """One run's value for a goal table row: a runs column, or a task window part."""
    if R is None:
        return None
    return R["run"].get(key) if kind == "run" else _part(R, key[0], key[1])


def _basis(runs, win_run):
    """Goal table rows: (label, all attempts, winning attempt, failed attempts) by meter."""
    def total(kind, key, only=None):
        return _sum_vals([_value(runs[k], kind, key) for k in runs if only is None or k == only])
    old = [str(k) for k in sorted(runs) if runs[k] and runs[k]["split_base"].startswith("package")]
    out = []
    for label, kind, key in BASIS:
        tot, win = total(kind, key), (total(kind, key, win_run) if win_run in runs else None)
        note = " · run %s split the package, not the CPU" % ", ".join(old) if key == "attributed_energy_uj" and old else ""
        out.append((label + note, tot, win, tot - win if tot is not None and win is not None else None))
    return out


def _goal_cost(runs, win_run):
    """What the goal cost: per run costs summed over distinct runs; the winning run's SoC energy as successful."""
    def total(key, only=None):
        return _sum_vals([runs[k]["cost"][key] for k in runs if runs[k] and (only is None or k == only)])
    cost = {k: total(k) for k in ("soc", "soc_dyn", "wall", "wall_dyn", "tokens")}
    cost["soc_win"] = total("soc", win_run) if win_run in runs else None
    cost["n_runs"] = len(runs)
    return cost


def _runs_of(conn, attempts, catalog, domains, ctx):
    """{run_id: run model} for the attempts' distinct stored runs, each with its stale baseline flag."""
    ids = sorted({a["run_id"] for a in attempts if a.get("run_id") and a["run_id"] > 0})
    runs = {rid: _run(conn, rid, catalog, domains, ctx["exclusions"]) for rid in ids}
    for R in (R for R in runs.values() if R):
        R["baseline_flag"] = _baseline_flag(R["baseline"], ctx["events"])
    return runs


def build(conn, catalog, goal_id=None, run_id=None, events=(), exclusions=()):
    """The goal model; with run_id the goal of that run (a run outside any goal stands alone)."""
    domains = _rows(conn, "SELECT domain_id, name, description, split_role, is_cumulative FROM energy_domains ORDER BY domain_id")
    goal, attempts = _select(conn, goal_id, run_id)
    ctx = {"events": events, "exclusions": list(exclusions)}
    runs = _runs_of(conn, attempts, catalog, domains, ctx)
    glaws = [x for x in el.evaluate_all(conn, catalog, sorted(runs)) if x[0]["id"][0] == "G"] if goal else []
    win_run = next((a["run_id"] for a in attempts if a.get("is_winning")), None)
    shown = {x["id"] for R in runs.values() if R for x in R["meters"]}
    return {"goal": goal, "attempts": attempts, "runs": runs, "goal_laws": glaws, "catalog": catalog["version"],
            "absent": [d["name"] for d in domains if d["domain_id"] not in shown], "basis": _basis(runs, win_run),
            "cost": _goal_cost(runs, win_run), "exclusions": ctx["exclusions"]}


def render_console(m):
    """Print the goal to the terminal (energy_show_console.py)."""
    from core.validation import energy_show_console
    energy_show_console.render(m)


def render_html(m, theme="dark"):
    """The goal as one self contained HTML page (energy_show_html.py)."""
    from core.validation import energy_show_html
    return energy_show_html.render(m, theme)
