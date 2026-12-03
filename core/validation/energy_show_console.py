"""
core/validation/energy_show_console.py: `alems show energy` in the terminal (rich panels).

Renders the model built by energy_show.build(): the goal's cost first (SoC and wall, gross and dynamic),
then the breakdown by meter with the goal laws, then one panel per attempt (windows, task package, CPU split,
GPU, this process by phase, every meter with its meaning and source, facts, run laws). Colours carry meaning:
green holds, red fails, yellow could not be checked here. Bars use █ and ░ so they read without colour.

Author: Deepak Panigrahy
Date: 2026-11-30
Version: 1.0.0
"""
from core.validation import energy_show as es

MARK_STYLE = {"✓": "green", "✗": "red", "·": "yellow"}
BAR_WIDTH = 16                                # characters per bar; wide enough to compare, narrow enough for 5 panels
STANDARD_NOTE = ("[dim]standard task_energy_v1: task energy = SoC gross over the task window; package = CPU + GPU + rest of SoC; "
                 "'this process' = agent CPU overhead; DCGM is a second GPU view, not added[/]")
METER_COLUMNS = (("meter", "left"), ("role", "left"), ("pre", "right"), ("task", "right"), ("post", "right"),
                 ("idle power", "right"), ("task idle", "right"), ("task dynamic", "right"), ("meaning · source", "left"))


def _bars(rows, total):
    """A grid of label, bar, value; rows: (label, value, is_idle). Idle parts are grey, the rest red."""
    from rich.table import Table
    t = Table.grid(padding=(0, 1))
    t.add_column(style="dim")
    t.add_column()
    t.add_column(justify="right")
    for lab, v, idle in rows:
        n = 0 if not v or not total else max(0, min(BAR_WIDTH, int(round(BAR_WIDTH * v / total))))
        t.add_row(lab, "[%s]%s[/][grey35]%s[/]" % ("grey62" if idle else "red", "█" * n, "░" * (BAR_WIDTH - n)), es.J(v))
    return t


def _laws(laws, exclusions):
    """One line of law marks; a failing law also shows its worst row."""
    from rich.text import Text
    marks, _ = es._law_marks(laws, exclusions)
    t = Text()
    for law, mark, note, _ in marks:
        t.append("%s %s " % (mark, law["id"]), style=MARK_STYLE.get(mark, ""))
        t.append("%s" % law.get("rule", ""), style="dim" if mark == "·" else "")
        t.append(" (%s)   " % note if note and mark == "✗" else "   ", style="red")
    return t


def _verdict(laws, exclusions):
    """The law set's verdict in its colour."""
    cls, text = es._verdict(laws, exclusions)
    return "[%s]%s[/]" % ({"ok": "green", "bad": "red", "warn": "yellow"}[cls], text)


def _goal_head(m):
    """Title of the goal panels: goal, task, workflow, outcome, attempts, law verdict."""
    g = m["goal"]
    return "[bold]Goal %s[/] · %s · %s · %s · %d attempts · laws %s" % (
        g["goal_id"], g.get("goal_type") or g.get("task_id") or "", g.get("workflow_type") or "",
        "[green]success[/]" if g.get("success") else "[red]failed[/]", len(m["attempts"]), _verdict(m["goal_laws"], m["exclusions"]))


def _cost_table(c):
    """What this task cost: SoC and wall, gross, dynamic, per output token, successful attempt."""
    from rich.table import Table
    t = Table(box=None, header_style="dim", pad_edge=False,
              title="[bold]What this task cost[/] (task window, all attempts)", title_justify="left")
    for col in ("boundary", "gross", "dynamic (gross − idle)", "per output token", "successful attempt"):
        t.add_column(col, justify="left" if col == "boundary" else "right")
    t.add_row("SoC (package)", "[bold red]%s[/]" % es.J(c["soc"]), es.J(c["soc_dyn"]), es.J(es._per(c["soc"], c["tokens"])), es.J(c["soc_win"]))
    t.add_row("wall (DC input)", "[bold]%s[/]" % es.J(c["wall"]), es.J(c["wall_dyn"]), es.J(es._per(c["wall"], c["tokens"])), "")
    return t


def _basis_table(basis):
    """The goal's energy by meter: all attempts, winning attempt, failed attempts."""
    from rich.table import Table
    t = Table(box=None, header_style="dim", pad_edge=False)
    for col in ("energy of this goal", "all attempts", "winning attempt", "failed attempts (overhead)"):
        t.add_column(col, justify="left" if col.startswith("energy") else "right")
    for label, tot, win, over in basis:
        t.add_row(label, es.J(tot), es.J(win), es.J(over))
    return t


def _print_goal(con, m):
    """The two goal panels: cost first, then the breakdown with the goal laws."""
    from rich.console import Group
    from rich.panel import Panel
    con.print(Panel(_cost_table(m["cost"]), border_style="red", title=_goal_head(m), title_align="left"))
    con.print(Panel(Group(_basis_table(m["basis"]), STANDARD_NOTE, _laws(m["goal_laws"], m["exclusions"])),
                    title="breakdown", title_align="left", border_style="grey35"))


def _windows_panel(R):
    """Run windows: package energy before, during and after the task."""
    from rich.panel import Panel
    pk = next((x for x in R["meters"] if x["name"] == "PACKAGE"), None)
    if not pk or pk["gross"]["task"] is None:
        return Panel("[dim italic]%s[/]" % es.WHY_READS, title="run windows", border_style="grey35")
    w = R["win_ns"]
    rows = [("%s %s" % (k, ("%.2fs" % (w[k] / 1e9)) if w.get(k) else ""), pk["gross"][k], False) for k, _, _ in es.WINDOWS]
    return Panel(_bars(rows, sum(v for v in pk["gross"].values() if v)), title="run windows", border_style="grey35")


def _split_panel(R):
    """The CPU split; a run stored with the old package rule is named as such."""
    from rich.panel import Panel
    r = R["run"]
    title = ("[red]OLD RULE: package split by CPU time · recompute this run[/]" if R["split_base"].startswith("package")
             else "CPU split %s · base CPU meters" % es.J(R["split"]))
    rows = [("this task", r.get("attributed_energy_uj"), False), ("other procs", R["ea"].get("unattributed_energy_uj"), True)]
    return Panel(_bars(rows, R["split"]), title=title, border_style="red")


def _gpu_panel(R):
    """GPU idle and dynamic, by phase when measured; never split by process."""
    from rich.console import Group
    from rich.panel import Panel
    G = R["gpu"]
    parts = [_bars([("idle", G["idle"], True), ("dynamic", G["dynamic"], False)], G["total"])]
    # by phase only when measured: what is missing is named once, below the meter table
    if any(v is not None for _, v in G["phases"]):
        parts.append(_bars([("  " + n, v, False) for n, v in G["phases"]], G["dynamic"]))
    body = Group(*parts, "[dim italic]by process: not split (GPU work is the model server's)[/]")
    return Panel(body, title="GPU %s (SPBM)" % es.J(G["total"]), border_style="red")


def _flow(R):
    """The five panels of one attempt, side by side."""
    from rich.columns import Columns
    from rich.panel import Panel
    r = R["run"]
    package = Panel(_bars([("idle", r.get("baseline_energy_uj"), True), ("dynamic", r.get("dynamic_energy_uj"), False)],
                          r.get("pkg_energy_uj")), title="task package %s" % es.J(r.get("pkg_energy_uj")), border_style="grey35")
    has_phases = any(r.get(c) is not None for _, c, _ in es.PHASES)
    process = Panel(_bars(es._phase_items(r), r.get("attributed_energy_uj")) if has_phases else "[dim italic]linear run: no phases[/]",
                    title="this process, CPU %s · %s" % (es.J(r.get("attributed_energy_uj")), es.llm_calls(r)),
                    border_style="grey35")
    return Columns([_windows_panel(R), package, _split_panel(R), _gpu_panel(R), process])


def _meter_table(R):
    """Every meter of this machine with gross per window, idle, dynamic, meaning and source; rest of SoC last."""
    from rich.table import Table
    t = Table(box=None, header_style="dim", pad_edge=False)
    for name, justify in METER_COLUMNS:
        t.add_column(name, justify=justify, no_wrap=(name != "meaning · source"))
    for x in R["meters"]:
        idle = ("%.2f ± %.2f W" % (x["idle_mean_w"], x["idle_std_w"] or 0)) if x["idle_mean_w"] is not None else "–"
        t.add_row(x["name"], x["role"] or "", es.J(x["gross"]["pre"]), es.J(x["gross"]["task"]), es.J(x["gross"]["post"]), idle,
                  es.J(x["idle_task"]), es.J(x["dynamic"]), "[dim]%s · %s[/]" % (x["meaning"] or "meaning not in catalog", x["source"]),
                  style="dim" if x["role"] == "view" else "")
    sr = R["parts"].get(("task", "soc_rest"))
    if sr:
        t.add_row("rest of SoC", "derived", "–", es.J(sr["gross_uj"]), "–", "–", es.J(sr["idle_uj"]), es.J(sr["dynamic_uj"]),
                  "[dim]package − CPU − GPU − memory: uncore, fabric, media, I/O · energy_parts_v1[/]")
    return t


def _context(R):
    """What ran: provider, model, site and task; serving engine; GPU memory traffic or why it is missing."""
    C = R["context"]
    e, sv, tr = C["exp"], C["serving"], C["traffic"]
    ran = " · ".join(str(x) for x in (e.get("provider"), e.get("model_name"), e.get("execution_site"), e.get("task_name")) if x)
    serve = es.serving_text(sv) if sv else "[dim]no snapshots[/]"
    return "[dim]ran[/] %s   [dim]serving[/] %s   [dim]GPU memory traffic[/] %s" % (ran or "–", serve, _traffic(C))


def _traffic(C):
    """Read and write volume per measurement scope, or the recorded reason it was not measured (amber)."""
    tr = C["traffic"]
    if tr.get("status") == "measured" and C["scopes"]:
        return " | ".join(es.traffic_text(x) for x in C["scopes"])
    return "[yellow]not measured: %s[/]" % (tr.get("reason") or "no record for this run")


def _facts(R):
    """Tools, failure reasons, heat and baseline in one line; a stale baseline is flagged in yellow."""
    r, t = R["run"], R["tools"]
    reasons = "recorded" if R["tool_failures_recorded"] else ("[yellow]not recorded[/]" if t.get("failed") else "none")
    temp = lambda k: ("%.1f C" % r[k]) if r.get(k) is not None else "–"
    line = "[dim]tools[/] %s calls · %s ok · %s failed · reasons %s   [dim]heat[/] start %s · peak %s   [dim]baseline[/] %s" % (
        t.get("calls") or 0, t.get("ok") or 0, t.get("failed") or 0, reasons, temp("start_temp_c"), temp("max_temp_c"),
        R["baseline"].get("baseline_id") or "–")
    return line + ("  [yellow]%s[/]" % R["baseline_flag"] if R.get("baseline_flag") else "")


def _calls_table(R):
    """LLM calls: tokens, timing, and the energy and GPU read traffic of each call window."""
    from rich.table import Table
    calls = R.get("calls") or []
    if not calls:
        return "[dim]LLM calls: none recorded[/]"
    t = Table(title="LLM calls · energy and GPU read traffic in each call window (by overlap)", title_justify="left",
              box=None, header_style="bold")
    for h in es.CALL_HEADS:
        t.add_column(h, justify="right")
    for c in calls:
        t.add_row(*es.call_cells(c))
    return t


def _print_attempt(con, a, R, exclusions):
    """One attempt's panel; an attempt whose run is not stored says so."""
    from rich.console import Group
    from rich.panel import Panel
    title = "[bold]Attempt %s[/] · %s%s → run %s" % (a.get("attempt_number"), a.get("outcome"),
                                                     " · [green]winning[/]" if a.get("is_winning") else "", a.get("run_id"))
    if not R:
        con.print(Panel("[red]run not in this store[/]", title=title, title_align="left"))
        return
    body = Group(_context(R), _calls_table(R), _flow(R), _meter_table(R), "[dim italic]not recorded in this store: %s[/]" % ", ".join(es.missing(R)), _facts(R),
                 "[bold]run laws[/] %s" % _verdict(R["laws"], exclusions), _laws(R["laws"], exclusions))
    con.print(Panel(body, title=title, title_align="left", border_style="red"))


def render(m):
    """Print the whole goal: cost, breakdown, missing meters, then every attempt."""
    from rich.console import Console
    con = Console()
    # The store first: the same goal id in another store is another goal
    con.print("[dim]%s · %s[/]" % (m.get("store", "store not given"), m["catalog"]))
    if m["goal"]:
        _print_goal(con, m)
    if m.get("absent"):
        con.print("[dim]catalog meters not present on this machine: %s[/]" % ", ".join(m["absent"]))
    for a in m["attempts"]:
        _print_attempt(con, a, m["runs"].get(a.get("run_id")), m["exclusions"])
