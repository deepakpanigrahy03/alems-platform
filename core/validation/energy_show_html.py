"""
core/validation/energy_show_html.py: `alems show energy --html`, one self contained page per goal.

Renders the model built by energy_show.build(), in the reference style: the answer first (what the task
cost at the SoC and at the wall), the goal's composition by who used the energy, the goal table and law gate,
then per attempt seven numbered stages (windows, task package, where dynamic went, CPU split, GPU, this
process over the task, every meter) with facts and the run law gate. Themes: dark (default) and white.
Colours carry meaning: green holds, red fails, amber could not be checked or is stale.

Author: Deepak Panigrahy
Date: 2026-11-30
Version: 1.0.0
"""
import html

from core.validation import energy_show as es

# Theme variables and the page style: one block, so the page needs no external file
THEMES = {
    "dark": ":root{--bg:#0a0c0f;--panel:#12151a;--panel2:#171b21;--line:#262b33;--text:#ecedef;--dim:#8b919b;--red:#ef4b55;"
            "--red2:#7d2a2f;--redbg:#3b1417;--ok:#3fb950;--okbg:#0f2a17;--amber:#e3a008;--amberbg:#2e2408;--gpu:#c9cdd3;"
            "--soc:#5d636d;--idle:#2a2f37;--bar:#1c2027}",
    "white": ":root{--bg:#ffffff;--panel:#ffffff;--panel2:#f6f7f9;--line:#d5d9df;--text:#111317;--dim:#5b616b;--red:#c62828;"
             "--red2:#ef9a9a;--redbg:#fde7e7;--ok:#1b7f3b;--okbg:#e6f4ea;--amber:#a86b00;--amberbg:#fff4d6;--gpu:#3d434c;"
             "--soc:#9aa0a8;--idle:#e7e9ed;--bar:#eceef1}",
}
CSS = """*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:13px/1.45 Inter,system-ui,sans-serif;padding:30px 34px}
.mono,small,td.v,th,.k .v,.num{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
h1{font-size:30px;letter-spacing:-.01em;margin:0 0 6px;text-align:center}h1 em{font-style:normal;background:var(--redbg);padding:0 10px;border-radius:6px}
.sub{color:var(--dim);font:12px ui-monospace,monospace;text-align:center;margin-bottom:24px}
.box{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px;position:relative}
.box.red{border-color:var(--red)}.box.amber{border-color:var(--amber)}
.hd{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px}
.hd h3{margin:0;font-size:15px;display:flex;align-items:center;gap:9px}.hd small{font-size:10.5px;color:var(--dim);letter-spacing:.07em;text-transform:uppercase}
.badge{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:50%;border:1.5px solid var(--red);color:var(--red);font:600 11px ui-monospace,monospace}
.num{font-size:22px;font-weight:600;margin:0 0 10px}.num.small{font-size:17px}
.grid{display:grid;gap:18px}.k6{grid-template-columns:repeat(6,1fr)}.k{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.k .l{color:var(--dim);font-size:11px;text-transform:uppercase;letter-spacing:.06em}.k .v{font-size:19px;font-weight:600;margin-top:4px}.k .s{color:var(--dim);font-size:11px}
.k.hot{border-color:var(--red)}.k.hot .v{color:var(--red)}.k .v{font-size:24px}
.flow{display:grid;grid-template-columns:repeat(5,1fr);gap:26px;margin-top:6px}
.flow .box+.box:before{content:"";position:absolute;left:-26px;top:34px;width:26px;height:2px;background:var(--red)}
.flow .box+.box:after{content:"";position:absolute;left:-8px;top:30px;border:5px solid transparent;border-left-color:var(--red)}
.row{display:grid;grid-template-columns:96px 1fr 76px;gap:8px;align-items:center;margin:5px 0;font-size:12.5px}
.row .lab{color:var(--dim)}.row .val{font-family:ui-monospace,monospace;text-align:right}
.bar{height:8px;background:var(--bar);border-radius:4px;overflow:hidden}.bar i{display:block;height:100%;background:var(--red);border-radius:4px}.bar i.idle{background:var(--soc)}
.stack{display:flex;height:26px;border-radius:6px;overflow:hidden;border:1px solid var(--line)}.stack span{display:block;height:100%}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:8px;font-size:11.5px;color:var(--dim)}.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px}
.legend b{color:var(--text);font-family:ui-monospace,monospace;font-weight:500;margin-left:4px}
.timeline{display:flex;height:34px;border-radius:6px;overflow:hidden;border:1px solid var(--line);margin-top:8px}
.timeline div{display:flex;align-items:center;justify-content:center;font:10.5px ui-monospace,monospace;color:#fff;overflow:hidden;white-space:nowrap;border-right:1px solid var(--bg)}
.why{color:var(--dim);font-style:italic;font-size:12px;margin-top:6px}.warn{color:var(--amber)}.bad{color:var(--red)}
table{width:100%;border-collapse:collapse;font-size:12px}td,th{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;vertical-align:top}
th{color:var(--dim);font-size:10.5px;letter-spacing:.06em;font-weight:400}td:first-child,th:first-child,td:nth-child(2),th:nth-child(2){text-align:left}
tr.view td{color:var(--dim)}.mean{display:block;color:var(--dim);font-size:10.5px;font-family:Inter,system-ui,sans-serif;max-width:420px}
.tag{font:10.5px ui-monospace,monospace;border:1px solid var(--dim);color:var(--dim);border-radius:5px;padding:1px 7px;letter-spacing:.05em}
.tag.ok{border-color:var(--ok);color:var(--ok);background:var(--okbg)}.tag.bad{border-color:var(--red);color:var(--red);background:var(--redbg)}
.tag.warn{border-color:var(--amber);color:var(--amber);background:var(--amberbg)}.tag.win{border-color:var(--ok);color:var(--ok)}
.gate{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}.law{border:1px solid var(--line);border-radius:8px;padding:8px 10px;display:flex;gap:9px;background:var(--panel2)}
.law .m{width:20px;height:20px;border-radius:5px;display:flex;align-items:center;justify-content:center;font:600 12px ui-monospace,monospace;color:var(--ok);border:1px solid var(--ok);flex:none}
.law.bad{border-color:var(--red)}.law.bad .m{color:var(--red);border-color:var(--red)}.law.na{border-color:var(--amber)}.law.na .m{color:var(--amber);border-color:var(--amber)}
.law .t{font-size:12px}.law .t b{font-family:ui-monospace,monospace;font-weight:600;margin-right:5px}.law .n{display:block;font:10.5px ui-monospace,monospace;color:var(--dim)}
.law.bad .n{color:var(--red)}.law.na .n{color:var(--amber)}
.attempt{margin:30px 0 0;padding-left:18px;border-left:3px solid var(--red)}.attempt>.hd h3{font-size:17px}
.facts{display:flex;flex-wrap:wrap;gap:8px 28px;font-size:12px}.facts span{color:var(--dim);margin-right:6px}
.foot{color:var(--dim);font:10.5px ui-monospace,monospace;margin-top:18px;line-height:1.6}
.gap{height:18px}@media print{body{padding:10px}.attempt{break-inside:avoid-page}}"""




def _bars(items, total):
    """Rows of label, bar, value; items: (label, value, css class of the bar)."""
    out = []
    for lab, v, cls in items:
        pct = 0 if not v or not total else max(0, min(100, 100.0 * v / total))
        out.append('<div class="row"><span class="lab">%s</span><span class="bar"><i class="%s" style="width:%.1f%%"></i></span>'
                   '<span class="val">%s</span></div>' % (html.escape(lab), cls, pct, es.J(v)))
    return "".join(out)


def _stack(segs):
    """One stacked bar with a legend; segs: (label, value, css colour). Negative parts are drawn as zero."""
    vals = [(l, v, c) for l, v, c in segs if v]
    tot = sum(max(0, v) for _, v, _ in vals)
    if not tot:
        return '<div class="why">no values to compose</div>'
    bar = "".join('<span style="width:%.2f%%;background:%s" title="%s %s"></span>' % (100.0 * max(0, v) / tot, c, html.escape(l), es.J(v))
                  for l, v, c in vals)
    leg = "".join('<span><i style="background:%s"></i>%s<b>%s · %.0f%%</b></span>' % (c, html.escape(l), es.J(v), 100.0 * max(0, v) / tot)
                  for l, v, c in vals)
    return '<div class="stack">%s</div><div class="legend">%s</div>' % (bar, leg)


def _gate(laws, title, exclusions):
    """The law gate: one tile per law, the verdict tag coloured by meaning."""
    marks, _ = es._law_marks(laws, exclusions)
    cls, text = es._verdict(laws, exclusions)
    tiles = "".join('<div class="law %s"><div class="m">%s</div><div class="t"><b>%s</b>%s<span class="n">%s</span></div></div>' % (
        c or ("na" if mark == "·" else ""), {"✓": "✓", "✗": "✗"}.get(mark, "!"), law["id"], html.escape(law.get("rule", "")),
        html.escape(note)) for law, mark, note, c in marks)
    return ('<div class="box"><div class="hd"><h3>%s</h3><span class="tag %s">GATE · %d CHECKS · %s</span></div><div class="gate">%s</div></div>'
            % (title, cls, len(marks), text, tiles))


def _box(n, title, tag, num, body, cls=""):
    """A numbered stage box of the flow."""
    return ('<div class="box %s"><div class="hd"><h3><span class="badge">%s</span>%s</h3><small>%s</small></div>%s%s</div>'
            % (cls, n, html.escape(title), html.escape(tag), ('<div class="num">%s</div>' % num) if num else "", body))


def _timeline(r):
    """The task as a strip: each phase as wide as its time, labelled with its energy."""
    ph = [(n, r.get(t), r.get(c)) for n, c, t in es.PHASES if t]
    tot = sum(v for _, v, _ in ph if v)
    if not tot:
        return '<div class="why">linear run: no phases</div>'
    colours = {"planning": "var(--red2)", "execution": "var(--red)", "synthesis": "#b5363e"}
    # a phase too short to see still gets a sliver (0.4 %) so it is never invisible
    cells = "".join('<div style="flex:%s;background:%s" title="%s %s · %s">%s</div>' % (
        max(v, tot * 0.004), colours.get(n, "var(--soc)"), n, es._ms(v), es.J(e), ("%s · %s" % (n, es.J(e))) if v / tot > 0.12 else "")
        for n, v, e in ph if v is not None)
    leg = "".join('<span><i style="background:%s"></i>%s<b>%s · %s</b></span>' % (colours.get(n, "var(--soc)"), n, es._ms(v), es.J(e))
                  for n, v, e in ph if v is not None)
    return '<div class="timeline">%s</div><div class="legend">%s</div>' % (cells, leg)


def _hero(c, title="What this task cost", why_wall="no wall reading for at least one run (run before wall readings, or no wall meter)",
          win=None, over=None, n_att=0):
    """The answer first: task energy at the SoC and at the wall, gross and dynamic, per token; successful and failed."""
    def card(label, g, d, cls, why):
        sub = ("dynamic %s · per output token %s" % (es.J(d), es.J(es._per(g, c["tokens"])))) if g is not None else html.escape(why)
        return '<div class="k %s"><div class="l">%s</div><div class="v">%s</div><div class="s">%s</div></div>' % (cls, label, es.J(g), sub)
    extra = ""
    if win is not None or over is not None:
        extra = ('<div class="k"><div class="l">successful attempt</div><div class="v">%s</div><div class="s">failed attempts %s · %d attempt(s)</div></div>'
                 % (es.J(win), es.J(over), n_att))
    return ('<div class="hd"><h3>%s</h3><small>task window · gross = what the boundary drew · dynamic = gross − measured idle</small></div>'
            '<div class="grid" style="grid-template-columns:repeat(%d,1fr)">%s%s%s</div>' % (
                title, 3 if extra else 2, card("task energy · SoC (package)", c["soc"], c["soc_dyn"], "hot", "not recorded for at least one run"),
                card("task energy · wall (DC input)", c["wall"], c["wall_dyn"], "", why_wall), extra))


def _attempt_head(a, R):
    """Attempt title line and its own cost cards."""
    r = R["run"]
    head = ('<div class="hd"><h3>Attempt %s · %s%s <span style="color:var(--dim);font-weight:400">→ run %s · %s · %s</span></h3>'
            '<small>%s</small></div>' % (a.get("attempt_number"), html.escape(str(a.get("outcome") or "")),
                                         ' <span class="tag win">WINNING</span>' if a.get("is_winning") else "", r["run_id"],
                                         html.escape(str(r.get("workflow_type") or "")), es.llm_calls(r),
                                         "task %.2f s" % ((r.get("task_duration_ns") or 0) / 1e9)))
    return head + _hero(R["cost"], "What this attempt cost", R["cost"]["wall_src"]) + '<div class="gap"></div>'


def _stage_windows(R):
    """Stage 1: package energy before, during and after the task."""
    pk, w = next((x for x in R["meters"] if x["name"] == "PACKAGE"), None), R["win_ns"]
    if not pk or pk["gross"]["task"] is None:
        return _box(1, "Run windows", "package", "", '<div class="why">%s</div>' % es.WHY_READS)
    rows = [("%s %s" % (k, ("%.2f s" % (w[k] / 1e9)) if w.get(k) else ""), pk["gross"][k], "") for k, _, _ in es.WINDOWS]
    return _box(1, "Run windows", "package", "", _bars(rows, sum(v for v in pk["gross"].values() if v)))


def _stage_split(R):
    """Stage 4: the CPU split; a run stored with the old package rule is shown red with the reason."""
    r = R["run"]
    if R["split_base"].startswith("package"):
        warn = ('<div class="why bad">Stored with the old rule: the whole package dynamic shared by CPU time. It overstates this '
                'process and charges it GPU energy. Recompute this run.</div>')
        rows = [("this process", r.get("attributed_energy_uj"), ""), ("other procs", R["ea"].get("unattributed_energy_uj"), "idle")]
        return _box(4, "CPU split", "old rule", es.J(R["split"]), warn + _bars(rows, R["split"]), "red")
    return _box(4, "CPU split", "by CPU time", es.J(R["split"]), _stack(
        [("this process", r.get("attributed_energy_uj"), "var(--red)"), ("other processes", R["ea"].get("unattributed_energy_uj"), "var(--red2)")]))


def _stage_gpu(R):
    """Stage 5: GPU idle and dynamic, by phase when measured; never split by process."""
    G = R["gpu"]
    # by phase only when measured; what is missing is named once in the facts box
    by_phase = _bars([(n, v, "") for n, v in G["phases"]], G["dynamic"]) if any(v is not None for _, v in G["phases"]) else ""
    body = (_bars([("idle", G["idle"], "idle"), ("dynamic", G["dynamic"], "")], G["total"]) + by_phase
            + '<div class="why">by process: not split (the model server&#39;s work)</div>')
    return _box(5, "GPU", "idle + dynamic", es.J(G["total"]), body)


def _flow(R):
    """Stages 1 to 5 joined by arrows: windows, task package, where dynamic went, CPU split, GPU."""
    r = R["run"]
    s2 = _box(2, "Task package", "idle + dynamic", es.J(r.get("pkg_energy_uj")),
              _bars([("idle", r.get("baseline_energy_uj"), "idle"), ("dynamic", r.get("dynamic_energy_uj"), "")], r.get("pkg_energy_uj")))
    s3 = _box(3, "Where dynamic went", "meters", es.J(r.get("dynamic_energy_uj")), _stack(
        [("CPU", es._part(R, "cpu", "dynamic_uj"), "var(--red)"), ("GPU", R["gpu"]["dynamic"], "var(--gpu)"),
         ("rest of SoC", es._part(R, "soc_rest", "dynamic_uj"), "var(--soc)")]))
    return '<div class="flow">%s%s%s%s%s</div>' % (_stage_windows(R), s2, s3, _stage_split(R), _stage_gpu(R))


def _process_box(r):
    """Stage 6: this process's CPU energy over the task, phases as wide as their time."""
    return ('<div class="box"><div class="hd"><h3><span class="badge">6</span>This process over the task</h3><small>CPU energy by phase · '
            'width = time</small></div><div class="num small">%s</div>%s</div>'
            % (es.J(r.get("attributed_energy_uj")), _timeline(r)))


def _meter_row(x):
    """One meter row: name with meaning and source, role, gross per window, idle power, task idle and dynamic."""
    idle = ("%.2f ± %.2f W" % (x["idle_mean_w"], x["idle_std_w"] or 0)) if x["idle_mean_w"] is not None else "–"
    return ('<tr class="%s"><td><b>%s</b><span class="mean">%s · %s</span></td><td>%s</td><td class="v">%s</td><td class="v">%s</td>'
            '<td class="v">%s</td><td class="v">%s</td><td class="v">%s</td><td class="v">%s</td></tr>' % (
                "view" if x["role"] == "view" else "", x["name"], html.escape(x["meaning"] or "meaning not in catalog"), x["source"],
                x["role"] or "", es.J(x["gross"]["pre"]), es.J(x["gross"]["task"]), es.J(x["gross"]["post"]), idle,
                es.J(x["idle_task"]), es.J(x["dynamic"])))


def _meters_box(R):
    """Stage 7: every meter of this machine; rest of SoC last; why parts are missing when they are."""
    rows = [_meter_row(x) for x in R["meters"]]
    sr = R["parts"].get(("task", "soc_rest"))
    if sr:
        rows.append('<tr><td><b>rest of SoC</b><span class="mean">package − CPU − GPU − memory: uncore, fabric, media, I/O · energy_parts_v1</span></td>'
                    '<td>derived</td><td class="v">–</td><td class="v">%s</td><td class="v">–</td><td class="v">–</td><td class="v">%s</td><td class="v">%s</td></tr>'
                    % (es.J(sr["gross_uj"]), es.J(sr["idle_uj"]), es.J(sr["dynamic_uj"])))
    return ('<div class="box"><div class="hd"><h3><span class="badge">7</span>Every meter of this machine</h3><small>counter reads at before, t0, t1, after · '
            'rails: sum of readings · idle = (mean − 2σ) × task</small></div><table><tr><th>METER</th><th>ROLE</th><th>PRE</th><th>TASK</th>'
            '<th>POST</th><th>IDLE POWER</th><th>TASK IDLE</th><th>TASK DYNAMIC</th></tr>%s</table>%s</div>' % (
                "".join(rows) or '<tr><td colspan="8" class="why">%s</td></tr>' % es.WHY_READS,
                "" if R["parts"] else '<div class="why">parts: %s</div>' % es.WHY_PARTS))


def _context_box(R):
    """What ran (provider, model, site, task), the serving engine, and GPU memory traffic or why it is missing."""
    C = R["context"]
    e, sv = C["exp"], C["serving"]
    ran = " · ".join(html.escape(str(x)) for x in (e.get("provider"), e.get("model_name"), e.get("execution_site"), e.get("task_name")) if x)
    serve = html.escape(es.serving_text(sv)) if sv else "no snapshots"
    tr = C["traffic"]
    traffic = (" | ".join(html.escape(es.traffic_text(x)) for x in C["scopes"])
               if tr.get("status") == "measured" and C["scopes"]
               else '<span class="warn">not measured: %s</span>' % html.escape(tr.get("reason") or "no record for this run"))
    return ('<div class="box"><div class="hd"><h3>What ran</h3></div><div class="facts"><div><span>run</span>%s</div>'
            '<div><span>serving</span>%s</div><div><span>GPU memory traffic</span>%s</div></div></div>' % (ran or "–", serve, traffic))


def _facts_box(R):
    """Tools and their failure reasons, heat, and the baseline (amber when measured before a machine event)."""
    r, t = R["run"], R["tools"]
    reasons = "recorded" if R["tool_failures_recorded"] else ('<span class="warn">not recorded</span>' if t.get("failed") else "none")
    temp = lambda k: ("%.1f C" % r[k]) if r.get(k) is not None else "–"
    flag = (' <span class="tag warn">%s</span>' % html.escape(R["baseline_flag"])) if R.get("baseline_flag") else ""
    return ('<div class="box"><div class="facts"><div><span>tools</span>%s calls · %s ok · %s failed · reasons %s</div>'
            '<div><span>heat</span>start %s · peak %s</div><div><span>baseline</span>%s%s</div>'
            '<div><span>not recorded</span>%s</div></div></div>' % (
                t.get("calls") or 0, t.get("ok") or 0, t.get("failed") or 0, reasons, temp("start_temp_c"), temp("max_temp_c"),
                html.escape(str(R["baseline"].get("baseline_id") or "–")), flag, html.escape(", ".join(es.missing(R)))))


def _calls_box(R):
    """LLM calls of the run: one row per call with the energy and GPU read traffic of its window."""
    calls = R.get("calls") or []
    if not calls:
        return '<div class="box"><div class="hd"><h3>LLM calls</h3></div><div class="why">none recorded</div></div>'
    head = "".join("<th>%s</th>" % html.escape(h) for h in es.CALL_HEADS)
    rows = "".join("<tr>%s</tr>" % "".join('<td class="v">%s</td>' % html.escape(x) for x in es.call_cells(c)) for c in calls)
    return ('<div class="box"><div class="hd"><h3>LLM calls</h3><small>energy and GPU read traffic in each call window, '
            'by overlap</small></div><table><tr>%s</tr>%s</table></div>' % (head, rows))


def _html_run(a, R, exclusions):
    """One attempt: its cost, the five stage flow, this process, every meter, facts, run laws."""
    gap = '<div class="gap"></div>'
    return '<section class="attempt">%s</section>' % (
        _attempt_head(a, R) + _context_box(R) + gap + _calls_box(R) + gap + _flow(R) + gap + _process_box(R["run"]) + gap + _meters_box(R) + gap + _facts_box(R)
        + gap + _gate(R["laws"], "Run laws", exclusions))


def _goal_table(basis):
    """The goal's energy by meter: all attempts, winning, failed attempts."""
    rows = "".join('<tr><td>%s</td><td class="v">%s</td><td class="v">%s</td><td class="v">%s</td></tr>' % (
        html.escape(l), es.J(t), es.J(w), es.J(o)) for l, t, w, o in basis)
    return '<table><tr><th>ENERGY OF THIS GOAL</th><th>ALL ATTEMPTS</th><th>WINNING</th><th>FAILED (OVERHEAD)</th></tr>%s</table>' % rows


def _composition(m):
    """The goal's dynamic SoC energy by who used it: this process, other CPU work, GPU, rest of SoC."""
    B = {l.strip(): t for l, t, _, _ in m.get("basis", [])}
    first = lambda key: next((v for k, v in B.items() if k.startswith(key)), None)
    cd, tp = first("CPU dynamic"), first("this process")
    other = (cd - tp) if cd is not None and tp is not None and cd >= tp else None    # old rule runs can exceed CPU dynamic
    return _stack([("this process (CPU)", tp, "var(--red)"), ("other processes (CPU)", other, "var(--red2)"),
                   ("GPU", first("GPU dynamic"), "var(--gpu)"), ("rest of SoC", first("rest of SoC dynamic"), "var(--soc)")])


def _goal_section(m):
    """The goal box (cost, composition, table) and the goal law gate."""
    g, c = m["goal"], m["cost"]
    over = next((o for l, _, _, o in m["basis"] if l.startswith("package total")), None)
    hero = _hero(c, win=c["soc_win"], over=over, n_att=len(m["attempts"]))
    return ('<div class="box"><div class="hd"><h3>Goal %s · %s · %s</h3><span><span class="tag %s">%s</span></span></div>'
            '%s<div class="gap"></div><div class="hd"><h3>Dynamic SoC energy of the goal (gross − idle), by who used it</h3>'
            '<small>all attempts · task windows</small></div>%s<div class="gap"></div>%s'
            '<div class="why">Standard task_energy_v1: task energy = SoC (package) gross over the task window. Package = CPU + GPU + rest of SoC. '
            '&#39;This process&#39; is the agent&#39;s CPU overhead, a part of CPU. DCGM is a second view of the GPU and is not added.</div></div>'
            '<div class="gap"></div>%s' % (
                g["goal_id"], html.escape(str(g.get("goal_type") or g.get("task_id") or "")), html.escape(str(g.get("workflow_type") or "")),
                "ok" if g.get("success") else "bad", "SUCCESS" if g.get("success") else "FAILED",
                hero, _composition(m), _goal_table(m.get("basis", [])), _gate(m["goal_laws"], "Goal laws", m["exclusions"])))


def _attempt_html(a, m):
    """One attempt, or why it cannot be shown."""
    R = m["runs"].get(a.get("run_id"))
    if R:
        return _html_run(a, R, m["exclusions"])
    return '<section class="attempt"><div class="why">attempt %s: run not in this store</div></section>' % a.get("attempt_number")


def render(m, theme="dark"):
    """The whole goal as one self contained page (no external files: it can be attached to a paper)."""
    g = m["goal"]
    title = "goal %s" % g["goal_id"] if g else "run %s" % (m["attempts"][0]["run_id"] if m["attempts"] else "")
    body = (_goal_section(m) if g else "") + "".join(_attempt_html(a, m) for a in m["attempts"])
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Energy of %s</title><style>%s%s</style></head><body>"
            "<h1>Where the energy of <em>%s</em> went</h1><div class='sub'>%s · %s · stored values only · every number read from the store</div>%s"
            "<div class='foot'>Catalog meters not on this machine: %s.<br>Gross = counter read at the window end − read at its start. "
            "Idle = (mean − 2σ) of the run&#39;s idle baseline × window. Dynamic = gross − idle. CPU split: the CPU meters&#39; dynamic energy shared "
            "by this process&#39;s busy CPU time. View meters (rails, second GPU meter) are shown, never summed. An italic note says why a value is missing.</div>"
            "</body></html>" % (html.escape(title), THEMES.get(theme, THEMES["dark"]), CSS, html.escape(title), html.escape(m.get("store", "store not given")), m["catalog"], body,
                                html.escape(", ".join(m.get("absent", [])) or "none")))
