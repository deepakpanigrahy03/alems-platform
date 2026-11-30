"""
core/validation/energy_show.py: the energy of one goal (all its attempts and runs) as a tree, with law verdicts.

Every value is read from the store (goal_execution, goal_attempt, runs, run_boundary_reads, run_energy_parts,
energy_domains, idle_baselines, idle_baseline_domains, energy_attribution, orchestration_events,
tool_failure_events); the view only subtracts counter reads at two marks and multiplies idle power by a window.
A value that is not there says why. Meters come from energy_domains, so every platform shows its own tree.
Rendered as a console tree (default) or one self contained HTML page (themes: dark default, white). Read only.

Author: Deepak Panigrahy
Date: 2026-11-30
Version: 2.0.0
"""
import html
import sqlite3

from core.validation import energy_laws as el

WINDOWS = (("pre", "before", "t0"), ("task", "t0", "t1"), ("post", "t1", "after"))
PHASES = (("planning", "planning_energy_uj", "planning_time_ms"), ("execution", "execution_energy_uj", "execution_time_ms"),
          ("synthesis", "synthesis_energy_uj", "synthesis_time_ms"), ("between phases", "inter_phase_energy_uj", None))
ROLE_ORDER = (None, "cpu", "gpu", "memory", "other", "view")
WHY_PARTS = "not recorded (run before energy_parts_v1)"
WHY_READS = "not recorded (run before boundary reads)"
WHY_BATCH2 = "not yet measured (batch 2)"


def _rows(conn, sql, args=()):
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    except sqlite3.Error:
        return []
    finally:
        conn.row_factory = None


def _one(conn, sql, args=()):
    r = _rows(conn, sql, args)
    return r[0] if r else {}


def J(v, d=2):
    return "–" if v is None else "%.*f J" % (d, v / 1e6)


# ---------------------------------------------------------------- model

def _meters(conn, run, domains):
    """Per meter: role, gross per window from counter reads, idle W used, idle and dynamic in the task window."""
    reads = {}
    for x in _rows(conn, "SELECT mark, domain_id, value_uj, mark_wall_ns FROM run_boundary_reads WHERE run_id = ?",
                   (run["run_id"],)):
        reads.setdefault(x["domain_id"], {})[x["mark"]] = (x["value_uj"], x["mark_wall_ns"])
    idle = {x["domain_id"]: x for x in _rows(conn, "SELECT domain_id, power_watts, std_watts FROM idle_baseline_domains "
                                                   "WHERE baseline_id = ?", (run.get("baseline_id"),))}
    marks = {}
    for d in reads.values():
        for mk, (_, ns) in d.items():
            if ns:
                marks[mk] = ns
    win_ns = {w: (marks[b2] - marks[a]) if a in marks and b2 in marks else None for w, a, b2 in WINDOWS}
    out = []
    for dom in domains:
        did = dom["domain_id"]
        if did not in reads and did not in idle:
            continue
        gross = {}
        for w, a, b2 in WINDOWS:
            r = reads.get(did, {})
            gross[w] = (r[b2][0] - r[a][0]) if a in r and b2 in r else None
        i = idle.get(did)
        idle_w = max(0.0, i["power_watts"] - 2 * (i["std_watts"] or 0)) if i else None
        task_ns = win_ns.get("task") or run.get("task_duration_ns")
        idle_task = idle_w * task_ns / 1e3 if idle_w is not None and task_ns else None
        dyn = gross["task"] - idle_task if gross["task"] is not None and idle_task is not None else None
        out.append({"id": did, "name": dom["name"], "role": dom["split_role"], "cumulative": dom["is_cumulative"],
                    "gross": gross, "idle_w": idle_w, "idle_mean_w": i and i["power_watts"], "idle_std_w": i and i["std_watts"],
                    "idle_task": idle_task, "dynamic": dyn})
    out.sort(key=lambda m: (ROLE_ORDER.index(m["role"]) if m["role"] in ROLE_ORDER else 5, m["id"]))
    return out, win_ns


def _run(conn, run_id, catalog, domains):
    r = _one(conn, "SELECT * FROM runs WHERE run_id = ?", (run_id,))
    if not r:
        return None
    meters, win_ns = _meters(conn, r, domains)
    parts = {(x["window_name"], x["part"]): x for x in _rows(
        conn, "SELECT window_name, part, gross_uj, idle_uj, dynamic_uj FROM run_energy_parts WHERE run_id = ?", (run_id,))}
    ea = _one(conn, "SELECT * FROM energy_attribution WHERE run_id = ?", (run_id,))
    att, un = r.get("attributed_energy_uj"), ea.get("unattributed_energy_uj")
    split = att + un if att is not None and un is not None else None
    base = "unknown"
    if split is not None and r.get("dynamic_energy_uj") is not None:
        base = "package (run before the CPU split)" if abs(split - r["dynamic_energy_uj"]) <= 1 else "CPU meters"
    tools = _one(conn, "SELECT COUNT(*) calls, SUM(tool_success = 1) ok, SUM(tool_success = 0) failed FROM orchestration_events "
                       "WHERE run_id = ? AND event_type = 'tool_call'", (run_id,))
    tfe = _one(conn, "SELECT COUNT(*) n FROM tool_failure_events WHERE run_id = ?", (run_id,)).get("n")
    bl = _one(conn, "SELECT baseline_id, timestamp FROM idle_baselines WHERE baseline_id = ?", (r.get("baseline_id"),))
    laws = [x for x in el.evaluate_all(conn, catalog, [run_id]) if x[0]["id"][0] in "RPT"]
    return {"run": r, "meters": meters, "win_ns": win_ns, "parts": parts, "ea": ea, "split": split, "split_base": base,
            "tools": tools, "tool_failures_recorded": tfe, "baseline": bl, "laws": laws}


def build(conn, catalog, goal_id=None, run_id=None):
    """The goal tree; with run_id only that run's goal is shown (a run outside any goal stands alone)."""
    domains = _rows(conn, "SELECT domain_id, name, split_role, is_cumulative FROM energy_domains ORDER BY domain_id")
    if goal_id is None and run_id is not None:
        goal_id = _one(conn, "SELECT goal_id FROM goal_attempt WHERE run_id = ?", (run_id,)).get("goal_id")
    if goal_id is None and run_id is None:
        goal_id = _one(conn, "SELECT MAX(goal_id) g FROM goal_execution").get("g")
    goal = _one(conn, "SELECT * FROM goal_execution WHERE goal_id = ?", (goal_id,)) if goal_id is not None else {}
    attempts = _rows(conn, "SELECT * FROM goal_attempt WHERE goal_id = ? ORDER BY attempt_number", (goal_id,)) if goal else []
    if not attempts and run_id is not None:
        attempts = [{"attempt_number": None, "run_id": run_id, "outcome": "", "is_winning": None, "energy_uj": None}]
    runs = {}
    for a in attempts:
        if a.get("run_id") and a["run_id"] > 0 and a["run_id"] not in runs:
            runs[a["run_id"]] = _run(conn, a["run_id"], catalog, domains)
    ids = sorted(runs)
    glaws = [x for x in el.evaluate_all(conn, catalog, ids) if x[0]["id"][0] == "G"] if goal else []
    return {"goal": goal, "attempts": attempts, "runs": runs, "goal_laws": glaws, "catalog": catalog["version"]}


def _law_marks(laws):
    out, bad = [], 0
    for law, rows, err in laws:
        if err or not rows:
            out.append((law, "·", "not applicable here", ""))
            continue
        mark, ok, nb, un, note = el.summary(law, rows)
        bad += nb
        out.append((law, mark if ok or nb else "·", note if nb else ("not measured" if not ok else ""), "bad" if nb else ""))
    return out, bad


# ---------------------------------------------------------------- console

MARK_STYLE = {"✓": "green", "✗": "red", "·": "yellow"}


def _c_bars(rows, total):
    from rich.table import Table
    t = Table.grid(padding=(0, 1))
    t.add_column(style="dim")
    t.add_column()
    t.add_column(justify="right")
    for lab, v, idle in rows:
        n = 0 if not v or not total else max(0, min(16, int(round(16.0 * v / total))))
        t.add_row(lab, "[%s]%s[/][grey23]%s[/]" % ("grey50" if idle else "red", "█" * n, "█" * (16 - n)), J(v))
    return t


def _c_laws(laws):
    from rich.text import Text
    marks, _ = _law_marks(laws)
    t = Text()
    for law, mark, note, cls in marks:
        t.append("%s %s " % (mark, law["id"]), style=MARK_STYLE.get(mark, ""))
        t.append("%s" % law.get("rule", ""), style="dim" if mark == "·" else "")
        if note and mark == "✗":
            t.append(" (%s)" % note, style="red")
        t.append("   ")
    return t


def _c_verdict(laws):
    cls, text = _verdict(laws)
    return "[%s]%s[/]" % ({"ok": "green", "bad": "red", "warn": "yellow"}[cls], text)


def render_console(m):
    from rich.columns import Columns
    from rich.console import Console, Group
    from rich.panel import Panel
    from rich.table import Table
    con = Console()
    g = m["goal"]
    if g:
        head = "[bold]Goal %s[/] · %s · %s · %s · %d attempts · laws %s" % (
            g["goal_id"], g.get("goal_type") or g.get("task_id") or "", g.get("workflow_type") or "",
            "[green]success[/]" if g.get("success") else "[red]failed[/]", len(m["attempts"]), _c_verdict(m["goal_laws"]))
        tot = max(v for v in (g.get("total_energy_uj"), g.get("gpu_total_energy_uj"), 1) if v)
        con.print(Panel(Group(_c_bars([("all attempts", g.get("total_energy_uj"), False), ("winning", g.get("successful_energy_uj"), False),
                                       ("overhead", g.get("overhead_energy_uj"), True), ("GPU total", g.get("gpu_total_energy_uj"), True)], tot),
                              _c_laws(m["goal_laws"])), title=head, title_align="left", border_style="grey35"))
    for a in m["attempts"]:
        R = m["runs"].get(a.get("run_id"))
        title = "[bold]Attempt %s[/] · %s%s → run %s" % (a.get("attempt_number"), a.get("outcome"),
                                                         " · [green]winning[/]" if a.get("is_winning") else "", a.get("run_id"))
        if not R:
            con.print(Panel("[red]run not in this store[/]", title=title, title_align="left"))
            continue
        r, w = R["run"], R["win_ns"]
        pk = next((x for x in R["meters"] if x["name"] == "PACKAGE"), None)
        win = (_c_bars([("%s %s" % (k, ("%.2fs" % (w[k] / 1e9)) if w.get(k) else ""), pk["gross"][k], False) for k, _, _ in WINDOWS],
                       sum(v for v in pk["gross"].values() if v)) if pk and pk["gross"]["task"] is not None else "[dim italic]%s[/]" % WHY_READS)
        flow = Columns([
            Panel(win, title="run windows", border_style="grey35"),
            Panel(_c_bars([("idle", r.get("baseline_energy_uj"), True), ("dynamic", r.get("dynamic_energy_uj"), False)], r.get("pkg_energy_uj")),
                  title="task package %s" % J(r.get("pkg_energy_uj")), border_style="grey35"),
            Panel(_c_bars([("this task", r.get("attributed_energy_uj"), False), ("other procs", R["ea"].get("unattributed_energy_uj"), True)], R["split"]),
                  title="CPU split %s · base %s" % (J(R["split"]), R["split_base"]), border_style="red"),
            Panel(_c_bars([(n, r.get(c), False) for n, c, _ in PHASES], r.get("attributed_energy_uj"))
                  if any(r.get(c) is not None for _, c, _ in PHASES) else "[dim italic]linear run: no phases[/]",
                  title="this task %s" % J(r.get("attributed_energy_uj")), border_style="grey35")])
        mt = Table(box=None, header_style="dim", pad_edge=False)
        for c, j in (("meter", "left"), ("role", "left"), ("pre", "right"), ("task", "right"), ("post", "right"),
                     ("idle power", "right"), ("task idle", "right"), ("task dynamic", "right")):
            mt.add_column(c, justify=j, no_wrap=True)
        for x in R["meters"]:
            st = "dim" if x["role"] == "view" else ""
            mt.add_row(x["name"], x["role"] or "", J(x["gross"]["pre"]), J(x["gross"]["task"]), J(x["gross"]["post"]),
                       ("%.2f ± %.2f W" % (x["idle_mean_w"], x["idle_std_w"] or 0)) if x["idle_mean_w"] is not None else "–",
                       J(x["idle_task"]), J(x["dynamic"]), style=st)
        sr = R["parts"].get(("task", "soc_rest"))
        if sr:
            mt.add_row("rest of SoC", "package − parts", "–", J(sr["gross_uj"]), "–", "–", J(sr["idle_uj"]), J(sr["dynamic_uj"]))
        t = R["tools"]
        facts = "[dim]tools[/] %s calls · %s ok · %s failed · reasons %s   [dim]heat[/] start %s · peak %s   [dim]baseline[/] %s" % (
            t.get("calls") or 0, t.get("ok") or 0, t.get("failed") or 0,
            "recorded" if R["tool_failures_recorded"] else ("[yellow]not recorded[/]" if t.get("failed") else "none"),
            ("%.1f C" % r["start_temp_c"]) if r.get("start_temp_c") is not None else "–",
            ("%.1f C" % r["max_temp_c"]) if r.get("max_temp_c") is not None else "–", R["baseline"].get("baseline_id") or "–")
        notes = []
        if not R["parts"]:
            notes.append("parts: " + WHY_PARTS)
        notes.append("LLM window / orchestration: " + WHY_BATCH2)
        con.print(Panel(Group(flow, mt, "[dim italic]%s[/]" % " · ".join(notes), facts,
                              "[bold]run laws[/] %s" % _c_verdict(R["laws"]), _c_laws(R["laws"])),
                        title=title, title_align="left", border_style="red"))


# ---------------------------------------------------------------- html

THEMES = {
    "dark": ":root{--bg:#0b0d10;--panel:#14171c;--line:#2a2f37;--text:#e8e8ea;--dim:#8a909a;--red:#e5484d;--redbg:#3a1416;--ok:#3fb950;--amber:#d29922;--bar:#1d2128;--idle:#4a505a}",
    "white": ":root{--bg:#ffffff;--panel:#ffffff;--line:#d0d4da;--text:#111;--dim:#5b616b;--red:#c62828;--redbg:#fde7e7;--ok:#1b7f3b;--amber:#b7791f;--bar:#eceef1;--idle:#9aa0a8}",
}
CSS = """*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:13px/1.45 Inter,system-ui,sans-serif;padding:26px}
h1{font-size:24px;margin:0 0 4px}h1 em{font-style:normal;background:var(--redbg);padding:0 8px;border-radius:4px}
h2{font-size:15px;margin:0 0 8px;display:flex;justify-content:space-between;align-items:baseline}
small,.mono,td.v,th{font-family:ui-monospace,Menlo,monospace}small{font-size:11px;color:var(--dim);letter-spacing:.05em}
.sub{color:var(--dim);font:12px ui-monospace,monospace;margin-bottom:16px}
.box{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:16px;break-inside:avoid}
.box.hot{border-color:var(--red)}.num{font:600 20px ui-monospace,monospace;margin:2px 0 8px}
.flow{display:grid;grid-template-columns:repeat(4,1fr);gap:18px}.flow .box{margin:0;position:relative}
.flow .box+.box:before{content:"";position:absolute;left:-18px;top:30px;width:18px;height:2px;background:var(--red)}
.row{display:grid;grid-template-columns:100px 1fr 80px;gap:8px;align-items:center;margin:4px 0}
.row .lab{color:var(--dim)}.row .val{font-family:ui-monospace,monospace;text-align:right}
.bar{height:7px;background:var(--bar);border-radius:4px;overflow:hidden}.bar i{display:block;height:100%;background:var(--red)}.bar i.idle{background:var(--idle)}
table{width:100%;border-collapse:collapse;font-size:12px}td,th{padding:5px 8px;border-bottom:1px solid var(--line);text-align:left}
th{color:var(--dim);font-size:10.5px;letter-spacing:.05em;font-weight:400;text-align:right}th:nth-child(-n+2){text-align:left}td.v{text-align:right}tr.view td{color:var(--dim)}
.why{color:var(--dim);font-style:italic}.tag{font:10.5px ui-monospace,monospace;border:1px solid var(--dim);color:var(--dim);border-radius:4px;padding:0 6px}.tag.ok{border-color:var(--ok);color:var(--ok)}.tag.bad{border-color:var(--red);color:var(--red)}.tag.warn{border-color:var(--amber);color:var(--amber)}.tag.win{border-color:var(--ok);color:var(--ok)}
.laws{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}.law{border:1px solid var(--line);border-radius:6px;padding:5px 8px;font-size:12px}
.law b{font-family:ui-monospace,monospace;color:var(--ok);margin-right:6px}.law.bad{border-color:var(--red)}.law.bad b{color:var(--red)}.law.na b{color:var(--amber)}.law.na{border-color:var(--amber)}.law.na .n{color:var(--amber)}
.law .n{display:block;font:10.5px ui-monospace,monospace;color:var(--dim)}.law.bad .n{color:var(--red)}
.facts{display:grid;grid-template-columns:repeat(3,1fr);gap:8px 18px;font-size:12px}.facts span{color:var(--dim)}
.attempt{border-left:3px solid var(--red);padding-left:16px;margin:22px 0}.foot{color:var(--dim);font:10.5px ui-monospace,monospace;margin-top:12px}
@media print{body{padding:0}.attempt{break-inside:auto}}"""


def _bars(items, total):
    out = []
    for lab, v, cls in items:
        pct = 0 if not v or not total else max(0, min(100, 100.0 * v / total))
        out.append('<div class="row"><span class="lab">%s</span><span class="bar"><i class="%s" style="width:%.1f%%"></i></span>'
                   '<span class="val">%s</span></div>' % (html.escape(lab), cls, pct, J(v)))
    return "".join(out)


def _verdict(laws):
    """(css class, text) of a law set: red when any row fails, amber when some law could not be checked, green otherwise."""
    marks, bad = _law_marks(laws)
    na = sum(1 for _, mark, _, _ in marks if mark == "·")
    if bad:
        return "bad", "%d FAIL" % bad
    if na:
        return "warn", "%d HOLD · %d NOT CHECKED" % (len(marks) - na, na)
    return "ok", "ALL HOLD"


def _chips(laws):
    marks, bad = _law_marks(laws)
    return "".join('<div class="law %s"><b>%s %s</b>%s<span class="n">%s</span></div>' % (
        cls or ("na" if mark == "·" else ""), mark, law["id"], html.escape(law.get("rule", "")), html.escape(note))
        for law, mark, note, cls in marks), bad


def _html_run(a, R):
    r, w = R["run"], R["win_ns"]
    head = '<h2><span>Attempt %s · %s%s → run %s</span><small>%s</small></h2>' % (
        a.get("attempt_number"), html.escape(str(a.get("outcome") or "")),
        ' <span class="tag win">winning</span>' if a.get("is_winning") else "", r["run_id"],
        html.escape(str(r.get("workflow_type") or "")))
    pkg_rows = [("pre", w.get("pre")), ("task", w.get("task")), ("post", w.get("post"))]
    pk = next((x for x in R["meters"] if x["name"] == "PACKAGE"), None)
    whole = ('<div class="box"><h2>Run windows<small>PACKAGE</small></h2>%s</div>' % (
        _bars([("%s %s" % (k, ("%.2f s" % (ns / 1e9)) if ns else ""), pk["gross"][k] if pk else None, "") for k, ns in pkg_rows],
              sum(v for v in (pk["gross"].values() if pk else []) if v)) if pk and pk["gross"]["task"] is not None
        else '<div class="why">%s</div>' % WHY_READS))
    task = '<div class="box"><h2>Task package<small>IDLE + DYNAMIC</small></h2><div class="num">%s</div>%s</div>' % (
        J(r.get("pkg_energy_uj")), _bars([("idle", r.get("baseline_energy_uj"), "idle"), ("dynamic", r.get("dynamic_energy_uj"), "")],
                                         r.get("pkg_energy_uj")))
    cpu = ('<div class="box hot"><h2><span>CPU split</span><small>BASE: %s</small></h2><div class="num">%s</div>%s</div>' % (
        html.escape(R["split_base"].upper()), J(R["split"]), _bars(
            [("this task", r.get("attributed_energy_uj"), ""), ("other processes", R["ea"].get("unattributed_energy_uj"), "idle")],
            R["split"])))
    ph = [(n, r.get(c), "") for n, c, _ in PHASES]
    phases = '<div class="box"><h2>This task<small>PHASES</small></h2><div class="num">%s</div>%s<div class="why">LLM window / orchestration: %s</div></div>' % (
        J(r.get("attributed_energy_uj")), _bars(ph, r.get("attributed_energy_uj")) if any(v for _, v, _ in ph)
        else '<div class="why">linear run: no phases</div>', WHY_BATCH2)
    rows = []
    for x in R["meters"]:
        rows.append('<tr class="%s"><td>%s</td><td>%s</td><td class="v">%s</td><td class="v">%s</td><td class="v">%s</td>'
                    '<td class="v">%s</td><td class="v">%s</td><td class="v">%s</td></tr>' % (
                        "view" if x["role"] == "view" else "", x["name"], x["role"] or "", J(x["gross"]["pre"]), J(x["gross"]["task"]),
                        J(x["gross"]["post"]), ("%.2f ± %.2f W" % (x["idle_mean_w"], x["idle_std_w"] or 0)) if x["idle_mean_w"] is not None else "–",
                        J(x["idle_task"]), J(x["dynamic"])))
    sr = R["parts"].get(("task", "soc_rest"))
    if sr:
        rows.append('<tr><td>rest of SoC</td><td>package − parts</td><td class="v">–</td><td class="v">%s</td><td class="v">–</td>'
                    '<td class="v">–</td><td class="v">%s</td><td class="v">%s</td></tr>' % (J(sr["gross_uj"]), J(sr["idle_uj"]), J(sr["dynamic_uj"])))
    meters = ('<div class="box"><h2>Meters<small>COUNTER READS AT BEFORE, t0, t1, AFTER · IDLE = (MEAN − 2σ) × TASK</small></h2>'
              '<table><tr><th>METER</th><th>ROLE</th><th>PRE</th><th>TASK</th><th>POST</th><th>IDLE POWER</th><th>TASK IDLE</th>'
              '<th>TASK DYNAMIC</th></tr>%s</table>%s</div>' % (
                  "".join(rows) or '<tr><td colspan="8" class="why">%s</td></tr>' % WHY_READS,
                  "" if R["parts"] else '<div class="why">parts: %s</div>' % WHY_PARTS))
    t = R["tools"]
    facts = ('<div class="box"><div class="facts"><div><span>tools</span> %s calls · %s ok · %s failed · reasons %s</div>'
             '<div><span>heat</span> start %s · peak %s</div><div><span>baseline</span> %s</div></div></div>' % (
                 t.get("calls") or 0, t.get("ok") or 0, t.get("failed") or 0,
                 "recorded" if R["tool_failures_recorded"] else ("not recorded" if t.get("failed") else "none"),
                 ("%.1f C" % r["start_temp_c"]) if r.get("start_temp_c") is not None else "–",
                 ("%.1f C" % r["max_temp_c"]) if r.get("max_temp_c") is not None else "–",
                 html.escape(str(R["baseline"].get("baseline_id") or "–"))))
    chips, bad = _chips(R["laws"])
    vc, vt = _verdict(R["laws"])
    laws = '<div class="box"><h2>Run laws<small><span class="tag %s">%s</span></small></h2><div class="laws">%s</div></div>' % (
        vc, vt, chips)
    return '<section class="attempt">%s<div class="flow">%s%s%s%s</div><div style="height:16px"></div>%s%s%s</section>' % (
        head, whole, task, cpu, phases, meters, facts, laws)


def render_html(m, theme="dark"):
    g = m["goal"]
    body = []
    if g:
        title = "goal %s" % g["goal_id"]
        chips, bad = _chips(m["goal_laws"])
        vc, vt = _verdict(m["goal_laws"])
        body.append('<div class="box"><h2><span>Goal %s · %s · %s</span><small><span class="tag %s">%s</span> · %s · %d ATTEMPTS</small></h2><div class="num">%s</div>%s'
                    '<div class="laws" style="margin-top:10px">%s</div></div>' % (
                        g["goal_id"], html.escape(str(g.get("goal_type") or g.get("task_id") or "")),
                        html.escape(str(g.get("workflow_type") or "")), vc, vt, "SUCCESS" if g.get("success") else "FAILED",
                        len(m["attempts"]), J(g.get("total_energy_uj")), _bars(
                            [("winning", g.get("successful_energy_uj"), ""), ("overhead", g.get("overhead_energy_uj"), "idle"),
                             ("GPU total", g.get("gpu_total_energy_uj"), "idle")],
                            max(v for v in (g.get("total_energy_uj"), g.get("gpu_total_energy_uj"), 1) if v)), chips))
    else:
        title = "run %s" % (m["attempts"][0]["run_id"] if m["attempts"] else "")
    for a in m["attempts"]:
        R = m["runs"].get(a.get("run_id"))
        body.append(_html_run(a, R) if R else '<section class="attempt"><div class="why">attempt %s: run not in this store</div></section>'
                    % a.get("attempt_number"))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Energy of %s</title><style>%s%s</style></head><body>"
            "<h1>Where the energy of <em>%s</em> went</h1><div class='sub'>laws %s · stored values only</div>%s"
            "<div class='foot'>Gross = counter read at the window end − read at its start. Idle = (mean − 2σ) of the run's idle "
            "baseline × window. Dynamic = gross − idle. CPU split: CPU dynamic shared by this task's busy CPU time (base shown). "
            "View meters (rails, second GPU meter) are shown, never summed. A dash or an italic note means not stored, with the reason.</div>"
            "</body></html>" % (html.escape(title), THEMES.get(theme, THEMES["dark"]), CSS, html.escape(title), m["catalog"], "".join(body)))
