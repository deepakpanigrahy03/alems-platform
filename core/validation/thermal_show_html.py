"""
core/validation/thermal_show_html.py: the HTML page of `alems show thermal --html` (SPEC 46.19 v2 section 6).

One self contained page per thermal session (no network, prints well): the page frame, themes and base styles of
`show energy` (core/validation/energy_show_html.py THEMES and CSS), plus inline SVG charts:
  1  timeline     hottest chip zone over the session; goal bands coloured by outcome, pauses, idle; stop and start
                  levels, baseline, 85 C; heatguard stop and resume marks
  2  start, peak  per run: start and peak of the hottest zone as a dumbbell against the stop level (inherited heat
                  and headroom at a glance)
  3  TEG per goal exposure of each goal, coloured by outcome
  4  TCG per goal cycling counted alone and allocated from the session, side by side
  5  TCG budget   where the continuous count went (goals allocated + residual by kind) and why goals alone count
                  less (goal pieces + omitted + reset)
  6  zones        peak of every chip zone in every goal (display only)
  7  laws         one tile per law, trust and accounting
Every heat cost number comes from the HeatSpan Account; this module only draws it.
"""
import html

import numpy as np

W = 1100
OK, BAD, AMBER, BLUE, GREY, PURPLE = "#3fb950", "#ef4b55", "#e3a008", "#58a6ff", "#6e7681", "#bc8cff"
EXTRA_CSS = """
.th-grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin:10px 0 18px}
.th-k{border:1px solid var(--th-line);border-radius:10px;padding:10px 12px}
.th-k .l{opacity:.7;font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.th-k .v{font:600 20px ui-monospace,monospace;margin-top:4px}.th-k .s{opacity:.7;font-size:11px}
.th-k.bad{border-color:#ef4b55}.th-k.bad .v{color:#ef4b55}.th-k.ok .v{color:#3fb950}
.th-box{border:1px solid var(--th-line);border-radius:12px;padding:12px 14px;margin:0 0 16px}
.th-box h3{margin:0 0 4px;font-size:15px}.th-why{opacity:.7;font-size:12px;margin:2px 0 8px}
.th-laws{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:8px}
.th-law{border:1px solid var(--th-line);border-left:4px solid #6e7681;border-radius:8px;padding:6px 10px;font-size:12px}
.th-law.ok{border-left-color:#3fb950}.th-law.bad{border-left-color:#ef4b55}
.th-law b{font-family:ui-monospace,monospace}
.th-t{width:100%;border-collapse:collapse;font-size:12px}
.th-t td,.th-t th{padding:4px 7px;border-bottom:1px solid var(--th-line);text-align:right;font-family:ui-monospace,monospace}
.th-t td:first-child,.th-t th:first-child{text-align:left}
.th-model{display:flex;gap:10px;align-items:center;flex-wrap:wrap;border:1px solid var(--th-line);border-radius:10px;padding:9px 12px;margin:4px 0 12px}
.th-model b{font-size:14px}.th-chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-family:ui-monospace,monospace;border:1px solid var(--th-line)}
.th-bar{display:flex;height:10px;width:120px;border-radius:5px;overflow:hidden;background:rgba(127,127,127,.2)}
.th-k.warn{border-color:#e3a008}.th-k.warn .v{color:#e3a008}.th-t th{opacity:.7;font-weight:400;font-size:10.5px}
svg text{font-family:ui-monospace,monospace}
body{--th-line:rgba(127,127,127,.35)}
"""


def _e(x):
    return html.escape(str(x))


def _per(total, n):
    """Ratio of a HeatSpan session total to a goal count; None when undefined."""
    return None if total is None or not n else total / n


def _n(v, f="%.1f"):
    return "n/a" if v is None else f % v


def _ticks(lo, hi, n=5):
    if hi <= lo:
        return [lo]
    step = (hi - lo) / n
    mag = 10 ** np.floor(np.log10(step))
    step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= step), default=step)
    a = np.ceil(lo / step) * step
    return list(np.arange(a, hi + step * 0.01, step))


def _axes(x0, y0, w, h, xlo, xhi, ylo, yhi, xlab, ylab, xfmt=lambda v: "%g" % v):
    sx = lambda v: x0 + (v - xlo) / ((xhi - xlo) or 1) * w
    sy = lambda v: y0 + h - (v - ylo) / ((yhi - ylo) or 1) * h
    s = []
    for v in _ticks(ylo, yhi):
        s.append("<line x1='%.1f' x2='%.1f' y1='%.1f' y2='%.1f' stroke='currentColor' opacity='.12'/>" % (x0, x0 + w, sy(v), sy(v)))
        s.append("<text x='%.1f' y='%.1f' font-size='10' text-anchor='end' fill='currentColor' opacity='.7'>%g</text>" % (x0 - 5, sy(v) + 3, round(v, 2)))
    for v in _ticks(xlo, xhi, 8):
        s.append("<text x='%.1f' y='%.1f' font-size='10' text-anchor='middle' fill='currentColor' opacity='.7'>%s</text>" % (sx(v), y0 + h + 14, xfmt(v)))
    s.append("<text x='%.1f' y='%.1f' font-size='10' text-anchor='end' fill='currentColor' opacity='.7'>%s</text>" % (x0 + w, y0 + h + 28, _e(xlab)))
    s.append("<text x='%.1f' y='%.1f' font-size='10' fill='currentColor' opacity='.7'>%s</text>" % (x0, y0 - 6, _e(ylab)))
    return sx, sy, "".join(s)


def _hline(sx, sy, x0, x1, y, color, label, dash="5 4"):
    return ("<line x1='%.1f' x2='%.1f' y1='%.1f' y2='%.1f' stroke='%s' stroke-dasharray='%s'/>"
            "<text x='%.1f' y='%.1f' font-size='10' fill='%s' text-anchor='end'>%s</text>" % (
                sx(x0), sx(x1), sy(y), sy(y), color, dash, sx(x1) - 2, sy(y) - 3, color, _e(label)))


def _outcome_color(ok):
    return {True: OK, False: BAD}.get(ok, AMBER)


def timeline(d):
    t, y = np.asarray(d["trace_t"]), np.asarray(d["trace_y"])
    if len(t) == 0:
        return "<p>no valid samples in this session</p>"
    if len(t) > 4000:
        k = int(np.ceil(len(t) / 4000))
        t, y = t[::k], y[::k]
    lv = d["levels"]
    lo = min(float(y.min()), d["baseline_c"] or 1e9) - 3
    hi = max(float(y.max()), lv.get("stop_c") or 0) + 3   # no stop level (generic platform): scale to the data
    dur = d["duration_s"]
    h, x0, y0, w = 300, 48, 22, W - 70
    sx, sy, ax = _axes(x0, y0, w, h, 0, dur, lo, hi, "minutes since session start", "hottest chip zone C",
                       lambda v: "%g" % round(v / 60, 1))
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'>" % (W, h + 60), ax]
    for wv in d["windows"]:
        if wv.kind not in ("goal", "pause", "idle"):
            continue
        col = {"goal": _outcome_color(wv.success), "pause": BLUE, "idle": GREY}[wv.kind]
        op = {"goal": .22, "pause": .14, "idle": .10}[wv.kind]
        xa, xb = sx(max(wv.start, 0)), sx(min(wv.end, dur))
        tip = "%s %s %.0f to %.0f s" % (wv.id, {True: "success", False: "failure"}.get(wv.success, ""), wv.start, wv.end)
        s.append("<rect x='%.1f' y='%d' width='%.1f' height='%d' fill='%s' opacity='%.2f'><title>%s</title></rect>" % (
            xa, y0, max(xb - xa, .5), h, col, op, _e(tip)))
        if wv.kind == "goal" and xb - xa > 34:
            s.append("<text x='%.1f' y='%d' font-size='9' fill='%s' text-anchor='middle'>%s</text>" % (
                (xa + xb) / 2, y0 + 10, col, _e(wv.id.split(":")[-1])))
    if lv.get("stop_c") is not None:
        s.append(_hline(sx, sy, 0, dur, lv["stop_c"], BAD, "stop %g C" % lv["stop_c"]))
    if lv.get("start_c") is not None and lo < lv["start_c"] < hi:
        s.append(_hline(sx, sy, 0, dur, lv["start_c"], AMBER, "start level %g C" % lv["start_c"]))
    if 85 < hi:
        s.append(_hline(sx, sy, 0, dur, 85, AMBER, "85 C", "2 3"))
    if d["baseline_c"] is not None:
        s.append(_hline(sx, sy, 0, dur, d["baseline_c"], GREY, "loaded idle %.1f C" % d["baseline_c"], "2 3"))
    pts = " ".join("%.1f,%.1f" % (sx(a), sy(b)) for a, b in zip(t, y))
    s.append("<polyline fill='none' stroke='currentColor' stroke-width='1.3' points='%s'/>" % pts)
    for m in d["marks"]:
        x = sx(m[0])
        s.append("<line x1='%.1f' x2='%.1f' y1='%d' y2='%d' stroke='%s' stroke-width='1.5'><title>%s</title></line>"
                 "<text x='%.1f' y='%d' font-size='9' fill='%s'>%s</text>" % (
                     x, x, y0, y0 + h, PURPLE, _e("heatguard %s %s" % (m[1], m[2] or "")), x + 2, y0 + h - 4, PURPLE, _e(m[1])))
    s.append("</svg>")
    return "".join(s)


def dumbbell(d):
    rows = [r for r in d["runs"] if r["start"] is not None and r["peak"] is not None]
    if not rows:
        return "<p>no runs with start and peak</p>"
    stop = d["levels"].get("stop_c")
    lo = min(min(r["start"] for r in rows), d["baseline_c"] or 1e9) - 3
    hi = max(max(r["peak"] for r in rows), stop or 0) + 3
    h, x0, y0, w = 240, 48, 22, W - 70
    sx, sy, ax = _axes(x0, y0, w, h, -0.5, len(rows) - 0.5, lo, hi, "run", "C", lambda v: "")
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'>" % (W, h + 60), ax]
    if stop is not None:
        s.append(_hline(sx, sy, -0.5, len(rows) - 0.5, stop, BAD, "stop %g C" % stop))
    if d["baseline_c"] is not None:
        s.append(_hline(sx, sy, -0.5, len(rows) - 0.5, d["baseline_c"], GREY, "loaded idle", "2 3"))
    for i, r in enumerate(rows):
        x = sx(i)
        s.append("<line x1='%.1f' x2='%.1f' y1='%.1f' y2='%.1f' stroke='currentColor' opacity='.45' stroke-width='3'/>" % (x, x, sy(r["start"]), sy(r["peak"])))
        s.append("<circle cx='%.1f' cy='%.1f' r='4.5' fill='%s'><title>run %s start %.1f C</title></circle>" % (x, sy(r["start"]), BLUE, r["run"], r["start"]))
        s.append("<circle cx='%.1f' cy='%.1f' r='4.5' fill='%s'><title>run %s peak %.1f C, headroom %s</title></circle>" % (
            x, sy(r["peak"]), BAD if stop is not None and r["peak"] > stop else AMBER, r["run"], r["peak"],
            _n(None if stop is None else stop - r["peak"])))
        s.append("<text x='%.1f' y='%d' font-size='9' text-anchor='middle' fill='currentColor' opacity='.7'>%s</text>" % (x, y0 + h + 14, r["run"]))
    s.append("<text x='%d' y='14' font-size='10' fill='%s'>&#9679; start</text><text x='%d' y='14' font-size='10' fill='%s'>&#9679; peak</text>" % (W - 150, BLUE, W - 90, AMBER))
    s.append("</svg>")
    return "".join(s)


def bars(items, title_y, groups=None, h=200):
    """items: [(label, [values], [colors], tooltip)]; grouped vertical bars."""
    if not items:
        return "<p>no goals</p>"
    vals = [v for it in items for v in it[1] if v is not None]
    lo, hi = min(0.0, min(vals or [0])), max(vals or [1]) * 1.12 or 1
    x0, y0, w = 48, 22, W - 70
    sx, sy, ax = _axes(x0, y0, w, h, 0, len(items), lo, hi, "goal", title_y, lambda v: "")
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'>" % (W, h + 60), ax]
    k = len(items[0][1])
    slot = w / len(items)
    bw = slot * 0.8 / k
    for i, (lab, vs, cols, tip) in enumerate(items):
        for j, v in enumerate(vs):
            if v is None:
                continue
            xa = x0 + i * slot + slot * 0.1 + j * bw
            ya, yb = sy(max(v, 0)), sy(min(v, 0))
            s.append("<rect x='%.1f' y='%.1f' width='%.1f' height='%.1f' fill='%s' rx='2'><title>%s</title></rect>" % (
                xa, ya, max(bw - 1, 1), max(yb - ya, .5), cols[j], _e(tip[j] if isinstance(tip, list) else tip)))
            if bw > 16:
                s.append("<text x='%.1f' y='%.1f' font-size='9' text-anchor='middle' fill='currentColor'>%s</text>" % (
                    xa + bw / 2, ya - 3, ("%.1f" if abs(v) >= 10 else "%.2f") % v))
        s.append("<text x='%.1f' y='%d' font-size='9' text-anchor='middle' fill='currentColor' opacity='.7'>%s</text>" % (
            x0 + (i + 0.5) * slot, y0 + h + 14, _e(lab)))
    if groups:
        for j, (name, col) in enumerate(groups):
            s.append("<text x='%d' y='14' font-size='10' fill='%s'>&#9632; %s</text>" % (W - 300 + j * 140, col, _e(name)))
    s.append("</svg>")
    return "".join(s)


def budget(acc):
    """Two stacked bars that both add up to the continuous count C."""
    C = acc.cycling or 0
    if C <= 0:
        return "<p>no cycling in this session</p>"
    top = [("goals allocated", acc.cycling_goals_allocated, OK)] + [
        ("residual, %s" % k, v, c) for (k, v), c in zip(sorted(acc.residual_by_kind.items()), (BLUE, GREY, PURPLE, AMBER, BAD))]
    bot = [("goals counted alone (goal pieces)", acc.cycling_goal_pieces, OK), ("omitted (outside goals)", acc.omitted, BLUE),
           ("reset (cut into pieces)", acc.reset, BAD)]
    s = ["<svg viewBox='0 0 %d 150' width='100%%' xmlns='http://www.w3.org/2000/svg'>" % W]
    for row, (label, parts) in enumerate((("where continuous TCG went", top), ("why goals alone count less", bot))):
        y, x = 24 + row * 66, 10.0
        s.append("<text x='10' y='%d' font-size='11' fill='currentColor'>%s: %.3f eq cycles</text>" % (y - 6, _e(label), C))
        for name, v, col in parts:
            ww = max(v or 0, 0) / C * (W - 20)
            if ww <= 0:
                continue
            s.append("<rect x='%.1f' y='%d' width='%.1f' height='26' fill='%s' opacity='.85'><title>%s %.3f (%.0f%%)</title></rect>" % (
                x, y, ww, col, _e(name), v, 100 * v / C))
            if ww > 90:
                s.append("<text x='%.1f' y='%d' font-size='10' fill='#fff'>%s %.0f%%</text>" % (x + 5, y + 17, _e(name), 100 * v / C))
            x += ww
    s.append("</svg>")
    legend = lambda parts: " · ".join("<span style='color:%s'>&#9632;</span> %s %.3f" % (c, _e(n), v or 0) for n, v, c in parts)
    s.append("<div class='th-why'>%s<br>%s</div>" % (legend(top), legend(bot)))
    return "".join(s)


def zones(d):
    samples, windows, s0 = d["samples"], [w for w in d["windows"] if w.kind == "goal"], d["start_ns"]
    if not samples or not windows:
        return "<p>no zone data</p>"
    good = [r for r in samples if r[3]]
    if not good:
        return "<p>no valid zone samples</p>"
    t = (np.array([r[0] for r in good], dtype=float) - s0) / 1e9
    y = np.array([r[1] for r in good], dtype=float)
    zcol = np.array([str(r[2]) for r in good])          # zone ids (Linux) or sensor ids (macOS) as text
    zs = sorted(set(zcol), key=lambda s: (len(s), s))
    grid = np.full((len(zs), len(windows)), np.nan)
    for j, w in enumerate(windows):
        m = (t >= w.start) & (t < w.end)
        for i, z in enumerate(zs):
            v = y[m & (zcol == z)]
            if len(v):
                grid[i, j] = v.max()
    if np.all(np.isnan(grid)):           # goals without any zone sample (recorder paused): nothing to colour
        return "<p>no zone data inside the goal windows</p>"
    lo, hi = np.nanmin(grid), np.nanmax(grid)
    x0 = 70 if all(str(z).isdigit() for z in zs) else 160          # sensor ids need a wider label column
    cw, ch, y0 = min(70, (W - x0 - 20) / len(windows)), 22, 18
    col = lambda v: "hsl(%d,75%%,48%%)" % int(220 - 220 * ((v - lo) / ((hi - lo) or 1)))
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'>" % (W, y0 + ch * len(zs) + 40)]
    labels = d.get("zone_labels", {})
    for i, z in enumerate(zs):
        s.append("<text x='%d' y='%d' font-size='10' text-anchor='end' fill='currentColor'>%s</text>" % (x0 - 6, y0 + i * ch + 15, ("zone %s" % z) if str(z).isdigit() else _e(z)))
        for j, w in enumerate(windows):
            v = grid[i, j]
            if np.isnan(v):
                continue
            s.append("<rect x='%.1f' y='%d' width='%.1f' height='%d' fill='%s'><title>%s %s %s peak %.1f C</title></rect>" % (
                x0 + j * cw, y0 + i * ch, cw - 1, ch - 1, col(v), _e(w.id), z, _e(labels.get(str(z), "")), v))
            if cw > 34:
                s.append("<text x='%.1f' y='%d' font-size='9' text-anchor='middle' fill='#fff'>%.0f</text>" % (x0 + j * cw + cw / 2, y0 + i * ch + 15, v))
    for j, w in enumerate(windows):
        s.append("<text x='%.1f' y='%d' font-size='9' text-anchor='middle' fill='%s'>%s</text>" % (
            x0 + j * cw + cw / 2, y0 + ch * len(zs) + 14, _outcome_color(w.success), _e(w.id.split(":")[-1])))
    s.append("<text x='%d' y='%d' font-size='10' fill='currentColor' opacity='.7'>colour: %.1f C (blue) to %.1f C (red)</text>" % (
        x0, y0 + ch * len(zs) + 32, lo, hi))
    s.append("</svg>")
    return "".join(s)


def laws(results, tl):
    out = []
    for law, rows, err in results:
        if err:
            out.append("<div class='th-law bad'><b>%s</b> SQL error: %s</div>" % (_e(law["id"]), _e(err)))
            continue
        mark, ok, nb, un, note = tl.summary(law, rows or [])
        cls = "bad" if nb else ("ok" if ok else "")
        out.append("<div class='th-law %s'><b>%s</b> %s<br><span style='opacity:.7'>%d hold, %d fail, %d not checked%s</span></div>" % (
            cls, _e(law["id"]), _e(law.get("rule", "")), ok, nb, un, (" · worst " + _e(note)) if note else ""))
    return "<div class='th-laws'>%s</div>" % "".join(out)


def _table(head, rows):
    return "<table class='th-t'><tr>%s</tr>%s</table>" % ("".join("<th>%s</th>" % _e(h) for h in head),
                                                       "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in r) for r in rows))


def _kpi(label, value, sub="", cls=""):
    return "<div class='th-k %s'><div class='l'>%s</div><div class='v'>%s</div><div class='s'>%s</div></div>" % (cls, _e(label), _e(value), _e(sub))


CAT = {"reasoning": "#58a6ff", "qa": "#3fb950", "coding": "#bc8cff", "orchestration": "#e3a008", "planning": "#f778ba",
       "data_analysis": "#39c5cf", "translation": "#ff9f43"}
DIFF = {"easy": "#3fb950", "medium": "#e3a008", "hard": "#ef4b55"}


def _chip(text, color=None):
    if not text:
        return ""
    c = color or CAT.get(str(text), "#8b949e")
    return "<span class='th-chip' style='color:%s;border-color:%s'>%s</span>" % (c, c, _e(text))


def _cnt(n, color):
    return "<span style='color:%s'>%d</span>" % (color, n) if n else "0"


def _outcome_bar(n, ok, bad, mid):
    if not n:
        return ""
    seg = lambda v, c: "<span style='width:%.1f%%;background:%s'></span>" % (100.0 * v / n, c) if v else ""
    return "<div class='th-bar' title='%d correct, %d wrong, %d failed midway'>%s%s%s</div>" % (
        ok, bad, mid, seg(ok, OK), seg(bad, BAD), seg(mid, AMBER))


def _model_card(model, provider, ids):
    from core.validation.thermal_account import exp_range
    return ("<div class='th-model'><span style='opacity:.7;font-size:11px;text-transform:uppercase;letter-spacing:.06em'>"
            "model</span><b>%s</b>%s<span style='opacity:.7;font-size:12px'>experiments %s</span></div>" % (
                _e(model or "n/a"), _chip(provider, BLUE), _e(exp_range(ids))))


def window_label(w, attrs):
    if w.kind == "attempt":
        return "attempt %s (id %s, run %s)" % (attrs.get("attempt_number", "?"), w.id.split(":")[-1], attrs.get("run_id", "?"))
    return w.id.replace(":", " ")


def _state(w, attrs):
    if w.kind == "goal" and not attrs.get("completed"):
        return "failed midway"
    return {True: "correct", False: "wrong"}.get(w.success, "no verdict" if w.kind == "goal" else "failed midway")


def render(d, theme="dark"):
    """The page. d: session, store, catalog, acc (HeatSpan Account or None), info, runs, results, tl, levels, marks."""
    try:
        from core.validation.energy_show_html import CSS, THEMES
        theme_css = THEMES.get(theme, THEMES["dark"])
    except Exception:            # page still renders without the energy module
        CSS, theme_css = "body{font:13px system-ui;padding:24px}", ("body{background:#0d1117;color:#e6edf3}" if theme == "dark" else "body{background:#fff;color:#111}")
    acc, info, tl = d["acc"], d["info"], d["tl"]
    wattrs = {w.id: w.attrs for w in info.get("windows", [])}
    title = "Thermal view of session %s" % d["session"]
    b = ["<h1>%s</h1>" % _e(title),
         "<p style='opacity:.7;font-family:ui-monospace,monospace;font-size:12px'>%s</p>" % " · ".join(_e(x) for x in (
             [d.get("header") or "%s · %s" % (d["store"], d["catalog"])]
             + ([] if acc is None else ["HeatSpan %s" % acc.version, "params %s" % acc.params_hash[:16]])
             + ["baseline %s C (%s)" % (_n(info.get("baseline_c")), "loaded idle median" if d.get("header") else
                                      info.get("baseline_source", ""))]))]
    runs = d["runs"]
    peaks = [r["peak"] for r in runs if r["peak"] is not None]
    run_stops = [r["stop"] for r in runs if r["stop"] is not None]
    stop = min(run_stops) if run_stops else d["levels"].get("stop_c")    # the runs' own level (heatguard or profile)
    measured = [r["throttle_ns"] for r in runs if r["throttle_ns"] is not None]
    thr = sum(measured) / 1e9 if measured else None          # no NVIDIA counters: not measured, never 0 (MIC-1)
    k = []
    if acc is not None:
        k += [_kpi("exposure TEG", _n(acc.exposure, "%.1f") + " eq s", "positive part %s" % _n(acc.exposure_pos, "%.1f")),
              _kpi("cycling TCG", "%.2f eq cycles" % acc.cycling, "goals allocated %.2f" % acc.cycling_goals_allocated),
              _kpi("per goal TEG / TCG", "%s / %s" % (_n(_per(acc.exposure, acc.n_goals)), _n(_per(acc.cycling, acc.n_goals), "%.2f")),
                   "all %d goals (EPG)" % acc.n_goals),
              _kpi("per completed TECG / TCCG", "%s / %s" % (_n(_per(acc.exposure, info.get("n_completed"))),
                   _n(_per(acc.cycling, info.get("n_completed")), "%.2f")), "%d completed goals (EPCG)" % info.get("n_completed", 0)),
              _kpi("per success TESG / TCSG", "%s / %s" % (_n(acc.tesg_session), _n(acc.tcsg_session, "%.2f")),
                   "%d successful goals (EPSG)" % acc.n_success, "" if acc.n_success else "bad")]
    k += [_kpi("hottest peak", _n(max(peaks) if peaks else None) + " C",
               "headroom %s C to stop" % _n(None if not peaks or stop is None else stop - max(peaks)),
               "bad" if peaks and stop is not None and max(peaks) > stop else
               ("warn" if peaks and stop is not None and stop - max(peaks) < 5 else "ok")),
          _kpi("GPU throttle", _n(thr, "%.3f") + (" s" if thr is not None else ""),
               "NVML reason counters" if thr is not None else "no NVIDIA counters on this machine",
               "bad" if thr else ("ok" if thr is not None else ""))]
    if acc is not None:
        k.append(_kpi("time above 85 C", "%.0f s" % acc.above_s.get("85", 0), "92 C: %.0f s" % acc.above_s.get("92", 0),
                      "bad" if acc.above_s.get("85", 0) >= 1 else "ok"))
    sm = info.get("summary")
    if sm:
        st = [_kpi("recorded", "%.1f min" % (sm["recorded_s"] / 60),
                   "workload %s min" % ("n/a" if sm["workload_s"] is None else "%.1f" % (sm["workload_s"] / 60))),
              _kpi("goals run", "%d" % sm["goals"], "%d runs" % sm["runs"]),
              _kpi("completed", "%d" % sm["completed"], "answer came back (EPCG)", "ok" if sm["completed"] else ""),
              _kpi("correct", "%d" % sm["correct"], "correct answer (EPSG)", "ok" if sm["correct"] else ""),
              _kpi("wrong", "%d" % sm["wrong"], "completed, wrong answer", "bad" if sm["wrong"] else "ok"),
              _kpi("failed midway", "%d" % sm["failed_midway"], "request did not complete (EPG only)",
                   "bad" if sm["failed_midway"] else "ok"),
              _kpi("attempts", "%d" % sm["attempts"], "%d retries" % sm["retries"])]
        b.append("<div class='th-box'><h3>Session summary</h3><div class='th-grid'>%s</div>%s%s</div>" % (
            "".join(st),
            "".join(_model_card(m, pv, ids) for m, pv, ids in sm.get("models", [])),
            _table(("task", "category", "type", "difficulty", "goals", "outcome", "correct", "wrong", "failed midway", "retries"),
                   [(_e(t or "n/a"), _chip(c), _e(ty or ""), _chip(df, DIFF.get(str(df), GREY)), n, _outcome_bar(n, ok, bad, n - cp),
                     "<span style='color:%s'>%d</span>" % (OK, ok), _cnt(bad, BAD), _cnt(n - cp, AMBER), _cnt(rt, AMBER))
                    for (t, c, ty, df), (n, cp, ok, bad, rt) in sm["kinds"]]) if sm["kinds"] else ""))
    b.append("<div class='th-grid'>%s</div>" % "".join(k))
    box = lambda h, why, body: "<div class='th-box'><h3>%s</h3><div class='th-why'>%s</div>%s</div>" % (h, why, body)
    if acc is not None:
        b.append(box("Session timeline", "Hottest chip zone (HeatSpan trace). Bands: goals green (success), red (failure), "
                     "amber (unscored); pauses blue; idle grey. Dashed: stop and start levels, 85 C, loaded idle. Purple: heatguard marks.",
                     timeline(d)))
    b.append(box("Start and peak of every run", "Blue: hottest zone at the run's start; amber: its peak. The gap to the red "
                 "line is the headroom; a rising blue row is heat inherited from the run before.", dumbbell(d)))
    if acc is not None:
        goals = [w for w in acc.windows if w.kind == "goal"]
        b.append(box("Exposure TEG per goal", "Arrhenius equivalent seconds above the loaded idle baseline, per goal window.",
                     bars([(w.id.split(":")[-1], [w.exposure], [_outcome_color(w.success)],
                            "%s TEG %s eq s" % (w.id, _n(w.exposure, "%.2f"))) for w in goals], "TEG eq s")))
        b.append(box("Cycling TCG per goal", "Counted alone on the goal's own samples, and allocated from the continuous "
                     "session count (rule: %s)." % _e(acc.policy),
                     bars([(w.id.split(":")[-1], [w.cycling_isolated, w.cycling_allocated], [BLUE, OK],
                            ["%s alone %.3f" % (w.id, w.cycling_isolated), "%s allocated %.3f" % (w.id, w.cycling_allocated)])
                           for w in goals], "TCG eq cycles", [("TCG alone", BLUE), ("TCG allocated", OK)])))
        b.append(box("TCG budget", "Both bars add up to the continuous count. Counting goals alone loses the reset and the "
                     "cycling outside goals.", budget(acc)))
        b.append(box("Chip zones per goal", "Peak of every zone in every goal window (display only; HeatSpan uses the hottest "
                     "valid zone at each instant).", zones(d)))
        b.append(box("By goal and attempt", "", _table(
            ("window", "outcome", "start C", "peak C", "rise C", "TEG eq s", "TCG alone", "TCG allocated", "s >85 C", "coverage", "note"),
            [(_e(window_label(w, wattrs.get(w.id, {}))) if w.kind == "goal" else "&nbsp;&nbsp;" + _e(window_label(w, wattrs.get(w.id, {}))),
              _state(w, wattrs.get(w.id, {})), _n(w.start_c), _n(w.peak_c), _n(w.rise_c),
              _n(w.exposure, "%.2f"), "%.3f" % w.cycling_isolated, "%.3f" % w.cycling_allocated, "%.0f" % w.above_s.get("85", 0),
              _n(w.coverage, "%.2f"), _e(w.reason)) for w in acc.windows if w.kind in ("goal", "attempt")])))
    else:
        b.append(box("Heat cost", "", "<p>%s</p>" % _e(info.get("baseline_source", ""))))
    b.append(box("Trust per run", "", _table(
        ("run", "start C", "peak C", "stop C", "headroom C", "throttle s", "min clock MHz", "min margin C", "levels"),
        [(r["run"], _n(r["start"]), _n(r["peak"]), _n(r["stop"]), _n(None if r["peak"] is None or r["stop"] is None else r["stop"] - r["peak"]),
          _n(None if r["throttle_ns"] is None else r["throttle_ns"] / 1e9, "%.3f"), _n(r["clock"], "%.0f"), _n(r["margin"], "%.0f"), _e(r["levels"])) for r in runs])))
    b.append(box("Laws", "Trust laws from config/thermal_laws.yaml; accounting laws from HeatSpan.", laws(d["results"], tl)))
    notes = ["platform %s" % x for x in d.get("platforms", [])] + list(info.get("notes", [])) + d.get("extra_notes", [])
    b.append("<p style='opacity:.7;font-size:12px'>%s</p>" % "<br>".join(_e(n) for n in notes))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>%s</title><style>%s%s%s</style></head>"
            "<body>%s</body></html>" % (_e(title), theme_css, CSS, EXTRA_CSS, "".join(b)))


def _index_row(r, tl):
    """One index row: who and what ran, the heat cost, the peak, and how many law rows fail."""
    acc, info, sm = r["acc"], r["info"], (r["info"] or {}).get("summary") or {}
    labels = sorted({p["label"] for p in (r.get("plat") or {}).values()}) or ["n/a"]
    models = ", ".join(m or "n/a" for m, _, _ in sm.get("models", [])) or "n/a"
    peaks = [l for law, rows, _ in r["results"] if law["id"] == "peak_below_stop" for _, l, _, _, _ in rows or [] if l is not None]
    fails = sum(tl.summary(law, rows)[2] for law, rows, err in r["results"] if rows and not err)
    g = lambda name, f="%.2f": _n(getattr(acc, name, None), f) if acc is not None else "n/a"
    return ("<a href='%s'>%s</a>" % (_e(r["page"]), _e(r["session"])), _e(", ".join(labels)), _e(models),
            "%.0f" % (sm.get("recorded_s", 0) / 60), sm.get("goals", 0), sm.get("completed", 0), sm.get("correct", 0),
            sm.get("failed_midway", 0), sm.get("retries", 0), g("exposure", "%.1f"), g("cycling"), g("tesg_session", "%.1f"),
            g("tcsg_session"), _n(max(peaks) if peaks else None), "n/a" if acc is None else "%.0f" % acc.above_s.get("85", 0),
            "<span style='color:%s'>%d</span>" % (BAD if fails else OK, fails))


def render_index(rows, tl, theme="dark", header=""):
    """index.html for alems show thermal --all: one row per session, linked to its page."""
    try:
        from core.validation.energy_show_html import CSS, THEMES
        theme_css = THEMES.get(theme, THEMES["dark"])
    except Exception:            # the index still renders without the energy module
        CSS, theme_css = "body{font:13px system-ui;padding:24px}", ""
    head = ("session", "machine", "model", "min", "goals", "completed", "correct", "failed midway", "retries",
            "TEG eq s", "TCG", "TESG", "TCSG", "peak C", "s >85 C", "law rows failing")
    body = ("<h1>Thermal sessions</h1><p style='opacity:.7;font-family:ui-monospace,monospace;font-size:12px'>%s · %d sessions"
            "</p><div class='th-box'>%s</div><p style='opacity:.7;font-size:12px'>TEG exposure, TCG cycling (HeatSpan), TESG and "
            "TCSG per successful goal; peak is the hottest reading inside runs; open a session for its laws and charts.</p>" % (
                _e(header), len(rows), _table(head, [_index_row(r, tl) for r in rows])))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Thermal sessions</title><style>%s%s%s</style></head>"
            "<body>%s</body></html>" % (theme_css, CSS, EXTRA_CSS, body))


def board_totals(rows, tl, header):
    """board.json of one machine's --all run: its totals, for the leaderboard index over machines."""
    sms = [(r["info"] or {}).get("summary") or {} for r in rows]
    peaks = [l for r in rows for law, rws, _ in r["results"] if law["id"] == "peak_below_stop"
             for _, l, _, _, _ in rws or [] if l is not None]
    labels = sorted({p["label"] for r in rows for p in (r.get("plat") or {}).values()})
    add = lambda k: sum(sm.get(k, 0) or 0 for sm in sms)
    return {"header": header, "machines": labels, "sessions": len(rows), "goals": add("goals"),
            "completed": add("completed"), "correct": add("correct"), "failed_midway": add("failed_midway"),
            "retries": add("retries"), "peak_c": max(peaks) if peaks else None,
            "law_rows_failing": sum(tl.summary(law, rws)[2] for r in rows for law, rws, err in r["results"] if rws and not err)}


def render_board(entries, theme="dark"):
    """Leaderboard index over machines: entries are (folder, board.json dict), each linking to its own index."""
    try:
        from core.validation.energy_show_html import CSS, THEMES
        theme_css = THEMES.get(theme, THEMES["dark"])
    except Exception:            # the index still renders without the energy module
        CSS, theme_css = "body{font:13px system-ui;padding:24px}", ""
    head = ("machine", "store", "sessions", "goals", "completed", "correct", "failed midway", "retries",
            "hottest peak C", "law rows failing")
    rows = [("<a href='%s/index.html'>%s</a>" % (_e(f), _e(", ".join(b.get("machines") or [f]))), _e(b.get("header", "")),
             b.get("sessions", 0), b.get("goals", 0), b.get("completed", 0), b.get("correct", 0), b.get("failed_midway", 0),
             b.get("retries", 0), _n(b.get("peak_c")),
             "<span style='color:%s'>%d</span>" % (BAD if b.get("law_rows_failing") else OK, b.get("law_rows_failing", 0)))
            for f, b in entries]
    body = ("<h1>Thermal leaderboard</h1><p style='opacity:.7;font-size:12px'>%d machines · one row per machine; open a "
            "machine for its sessions, and a session for its laws and charts</p><div class='th-box'>%s</div>" % (
                len(rows), _table(head, rows)))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Thermal leaderboard</title><style>%s%s%s</style>"
            "</head><body>%s</body></html>" % (theme_css, CSS, EXTRA_CSS, body))
