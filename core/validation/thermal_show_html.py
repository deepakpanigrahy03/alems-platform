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
# night palette (one look for every thermal page): success, failure, heat and exposure, cycling, idle and baselines
# (slate blue, never grey), second goal; HOT marks the upper level (92 C)
OK, BAD, AMBER, BLUE, GREY, PURPLE, HOT = "#7ee2a8", "#ffad91", "#ffca78", "#7cc9ff", "#6f8fb3", "#c9a8ff", "#ff7a45"
ACCENT = "#69dcd3"
# temperature colour map of the thermal landscape (same stops everywhere: traces, zones, ridges)
T_LO, T_HI = 38.0, 96.0
T_STOPS = ((0.0, (8, 42, 66)), (0.25, (26, 140, 179)), (0.52, (92, 219, 235)), (0.74, (250, 219, 148)),
           (0.88, (255, 158, 51)), (1.0, (255, 84, 32)))


def tcolor(c):
    """Colour of a temperature on the landscape map (38 to 96 C), as rgb()."""
    u = max(0.0, min(1.0, (float(c) - T_LO) / (T_HI - T_LO)))
    k = next(i for i in range(1, len(T_STOPS)) if u <= T_STOPS[i][0] or i == len(T_STOPS) - 1)
    (a, A), (b, B) = T_STOPS[k - 1], T_STOPS[k]
    w = (u - a) / ((b - a) or 1)
    return "rgb(%d,%d,%d)" % tuple(round(x + (y - x) * w) for x, y in zip(A, B))


def ink_on(c):
    """Readable text colour on a cell of temperature c (dark ink on light cells)."""
    r, g, b = (int(x) for x in tcolor(c)[4:-1].split(","))
    return "#07111d" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 140 else "#ffffff"


def tgrad(gid, sy):
    """SVG gradient that colours a trace by its temperature (vertical, in the chart's own scale)."""
    stops = "".join("<stop offset='%.2f' stop-color='%s'/>" % (u, tcolor(T_LO + u * (T_HI - T_LO))) for u, _ in T_STOPS)
    return ("<defs><linearGradient id='%s' gradientUnits='userSpaceOnUse' x1='0' x2='0' y1='%.1f' y2='%.1f'>%s"
            "</linearGradient></defs>" % (gid, sy(T_LO), sy(T_HI), stops))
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
NIGHT_CSS = """
body{background:#07111d;color:#f1f5fa;--th-line:#30445a;font:15px/1.55 system-ui,-apple-system,'Segoe UI',sans-serif;padding:24px 32px;margin:0;max-width:none}   /* full width: pages are also shown inside frames */
h1{font:600 30px/1.2 Georgia,'Source Serif 4',serif;color:#f1f5fa;margin:0 0 6px}
h3{color:#f1f5fa}a{color:#69dcd3}a:hover{color:#9cefe8}
.th-box{background:#0e1c2c;border-color:#30445a}.th-k{background:#0e1c2c;border-color:#30445a}
.th-k .l,.th-why,.th-t th{color:#bdccdc;opacity:1}.th-k .v{color:#f1f5fa}
.th-k.bad{border-color:#ffad91}.th-k.bad .v{color:#ffad91}.th-k.ok .v{color:#7ee2a8}.th-k.warn{border-color:#ffca78}.th-k.warn .v{color:#ffca78}
.th-law{background:#0b1724;border-color:#30445a;border-left-color:#6f8fb3}.th-law.ok{border-left-color:#7ee2a8}.th-law.bad{border-left-color:#ffca78}
.th-t td{color:#f1f5fa}.th-t tr:hover td{background:#13263a}.th-model{background:#0e1c2c;border-color:#30445a}
.th-scale{display:flex;align-items:center;gap:8px;font:12px ui-monospace,monospace;color:#bdccdc;margin:6px 0 0}
.th-scale i{display:block;width:160px;height:8px;border-radius:4px}
.th-note{color:#bdccdc;font-size:13px}
.th-crumbs{font:13px ui-monospace,monospace;color:#bdccdc;margin:0 0 12px}.th-crumbs span{opacity:.6;margin:0 4px}.th-crumbs b{color:#f1f5fa}
.th-k .l[title],th[title]{cursor:help;text-decoration:underline dotted rgba(189,204,220,.5)}
line[data-sw].hl{stroke:#69dcd3!important;stroke-width:5!important;opacity:1!important}tr.hl td{background:#173049!important}
@media print{body{background:#fff!important;color:#111!important;padding:12px}.th-box,.th-k,.th-model,.th-law{background:#fff!important;border-color:#bbb!important}
.th-k .v,.th-t td,h1,h3{color:#111!important}.th-land canvas,.th-land .sw{display:none!important}.th-land svg{display:block!important}
svg[style*='background']{background:#fff!important}a{color:#111}}
"""


# glossary definitions shown on hover of every number's label (F6); words of the public glossary
DEFS = {
    "peak C": "Highest reading of the hottest valid sensor in the window.",
    "start C": "Hottest valid sensor at the start of the window.",
    "rise C": "Peak minus start.",
    "TEG eq s": "Thermal exposure: time weighted by the Arrhenius acceleration of temperature relative to the idle baseline, in equivalent seconds at that baseline.",
    "TCG eq cycles": "Thermal cycling: temperature swings counted by rainflow (ASTM E1049), weighted by their range, in equivalent cycles.",
    "heating rate C/s": "Largest rise over any 5 s inside the window, divided by 5.",
    "above 85 / 92 C s": "Seconds with the hottest valid sensor at or above 85 C and at or above 92 C.",
    "in its session": "Rank of this goal's peak among the goals of its session, and its share of the session's thermal exposure.",
    "exposure TEG": "Thermal exposure of the whole session (goals, pauses and idle), in equivalent seconds.",
    "cycling TCG": "Thermal cycling of the continuous session trace, in equivalent cycles.",
    "per success TESG / TCSG": "Thermal exposure and cycling of the session divided by its successful goals; failed work is included in the numerator.",
    "hottest peak": "Highest reading inside any model run of the session.",
    "time above 85 C": "Seconds at or above 85 C over the session.",
    "coverage": "Share of the window covered by valid temperature readings; below the floor, values are shown but not ranked.",
}


def _defn(label):
    return DEFS.get(label, "")


def crumbs(parts):
    """Where this page sits: machine index, session, goal, attempts and model runs (F2), each a link where a page exists (F5).
    parts: [(label, href or None), ...]."""
    return "<nav class='th-crumbs'>%s</nav>" % " <span>›</span> ".join(
        ("<a href='%s'>%s</a>" % (_e(h), _e(l))) if h else "<b>%s</b>" % _e(l) for l, h in parts)


def designer_note():
    """For hardware and package designers (F8): what the traces support and what they do not."""
    return _box("For hardware designers", "", "<p class='th-note'>The traces are readings of the machine's own sensors, "
                "not a map of the die: the hottest valid sensor at each instant stands for the chip. They show the "
                "temperature history a workload imposes (levels, time above thresholds, swing sizes and their timing) and can "
                "define use conditions for validation tests. They do not give junction temperatures between sensors, "
                "component stress, remaining lifetime or failure probability; thermal exposure and thermal cycling are "
                "stress indicators, not damage estimates.</p>")


def verify_line(what, how):
    """F6: how to check a table from exported files."""
    return "<p class='th-note'><b>Verify:</b> %s %s</p>" % (_e(what), how)


# one small script per page: a cursor on every 2D chart (time and temperature under the pointer) and the
# highlighting of a counted swing when its table row is clicked
CURSOR_JS = """
<script>(function(){document.querySelectorAll('svg.th-cur').forEach(function(sv){var m=JSON.parse(sv.getAttribute('data-m')),
t=m.t,y=m.y,ns='http://www.w3.org/2000/svg',ln=document.createElementNS(ns,'line'),dot=document.createElementNS(ns,'circle'),
tx=document.createElementNS(ns,'text');ln.setAttribute('stroke','#69dcd3');ln.setAttribute('stroke-dasharray','3 3');
dot.setAttribute('r','4');dot.setAttribute('fill','#69dcd3');tx.setAttribute('font-size','11');tx.setAttribute('fill','#f1f5fa');
[ln,dot,tx].forEach(function(e){e.style.display='none';e.style.pointerEvents='none';sv.appendChild(e)});
sv.addEventListener('mousemove',function(ev){var pt=sv.createSVGPoint();pt.x=ev.clientX;pt.y=ev.clientY;
var p=pt.matrixTransform(sv.getScreenCTM().inverse());if(p.x<m.x0||p.x>m.x0+m.w){return}
var tv=m.xlo+(p.x-m.x0)/m.w*(m.xhi-m.xlo),lo=0,hi=t.length-1;while(hi-lo>1){var mid=(lo+hi)>>1;if(t[mid]<tv)lo=mid;else hi=mid}
var i=Math.abs(t[lo]-tv)<Math.abs(t[hi]-tv)?lo:hi,X=m.x0+(t[i]-m.xlo)/(m.xhi-m.xlo)*m.w,Y=m.y0+m.h-(y[i]-m.ylo)/(m.yhi-m.ylo)*m.h;
ln.setAttribute('x1',X);ln.setAttribute('x2',X);ln.setAttribute('y1',m.y0);ln.setAttribute('y2',m.y0+m.h);dot.setAttribute('cx',X);dot.setAttribute('cy',Y);
tx.setAttribute('x',Math.min(X+8,m.x0+m.w-150));tx.setAttribute('y',m.y0+14);tx.textContent=(m.tl||'t')+' '+(m.tdiv?(t[i]/m.tdiv).toFixed(1):t[i].toFixed(1))+' · '+y[i].toFixed(1)+' C';
[ln,dot,tx].forEach(function(e){e.style.display=''})});
sv.addEventListener('mouseleave',function(){[ln,dot,tx].forEach(function(e){e.style.display='none'})})});
document.querySelectorAll('tr[data-sw]').forEach(function(r){r.style.cursor='pointer';r.addEventListener('click',function(){
var on=!r.classList.contains('hl');document.querySelectorAll('tr[data-sw]').forEach(function(x){x.classList.remove('hl')});
document.querySelectorAll('line[data-sw]').forEach(function(x){x.classList.remove('hl')});
if(on){r.classList.add('hl');document.querySelectorAll("line[data-sw='"+r.getAttribute('data-sw')+"']").forEach(function(x){x.classList.add('hl')})}})})})();</script>
"""


def _cursor_attr(x0, y0, w, h, xlo, xhi, ylo, yhi, t, y, tlabel="t", tdiv=None, n=1500):
    """data for the page cursor: the chart's mapping and the plotted points (thinned to about n)."""
    import json
    k = max(1, int(np.ceil(len(t) / n)))
    m = {"x0": x0, "y0": y0, "w": w, "h": h, "xlo": float(xlo), "xhi": float(xhi), "ylo": float(ylo), "yhi": float(yhi),
         "t": [round(float(v), 2) for v in list(t)[::k]], "y": [round(float(v), 2) for v in list(y)[::k]], "tl": tlabel}
    if tdiv:
        m["tdiv"] = tdiv
    return " class='th-cur' data-m='%s'" % _e(json.dumps(m))


LIGHT_CSS = """
:root.light body{background:#f7f9fc;color:#122235}
:root.light h1,:root.light h3,:root.light .th-k .v,:root.light .th-t td,:root.light .th-crumbs b{color:#122235}
:root.light a{color:#006a67}:root.light a:hover{color:#004f4d}
:root.light .th-box,:root.light .th-k,:root.light .th-model{background:#fff;border-color:#ccd6e1}
:root.light .th-law{background:#f8fafc;border-color:#ccd6e1}
:root.light .th-k .l,:root.light .th-why,:root.light .th-t th,:root.light .th-note,:root.light .th-crumbs,:root.light .th-scale{color:#35485f}
:root.light .th-t tr:hover td{background:#eef3f8}:root.light tr.hl td{background:#dcebf5!important}
:root.light line[data-sw].hl{stroke:#006a67!important}
:root.light [style*='color:#7ee2a8']{color:#0b6b3a!important}:root.light [fill='#7ee2a8']{fill:#0b6b3a}:root.light [stroke='#7ee2a8']{stroke:#0b6b3a}
:root.light [style*='color:#ffad91']{color:#a53619!important}:root.light [fill='#ffad91']{fill:#a53619}:root.light [stroke='#ffad91']{stroke:#a53619}
:root.light [style*='color:#ffca78']{color:#914900!important}:root.light [fill='#ffca78']{fill:#914900}:root.light [stroke='#ffca78']{stroke:#914900}
:root.light [style*='color:#7cc9ff']{color:#1d5fa8!important}:root.light [fill='#7cc9ff']{fill:#1d5fa8}:root.light [stroke='#7cc9ff']{stroke:#1d5fa8}
:root.light [style*='color:#6f8fb3']{color:#4a6178!important}:root.light [fill='#6f8fb3']{fill:#4a6178}:root.light [stroke='#6f8fb3']{stroke:#4a6178}
:root.light [style*='color:#c9a8ff']{color:#5925dc!important}:root.light [fill='#c9a8ff']{fill:#5925dc}:root.light [stroke='#c9a8ff']{stroke:#5925dc}
:root.light [style*='color:#ff7a45']{color:#b3401a!important}:root.light [fill='#ff7a45']{fill:#b3401a}:root.light [stroke='#ff7a45']{stroke:#b3401a}
:root.light [style*='color:#69dcd3']{color:#006a67!important}:root.light [fill='#69dcd3']{fill:#006a67}:root.light [stroke='#69dcd3']{stroke:#006a67}
:root.light [style*='color:#f1f5fa']{color:#122235!important}:root.light [fill='#f1f5fa']{fill:#122235}:root.light [stroke='#f1f5fa']{stroke:#122235}
:root.light [style*='color:#bdccdc']{color:#35485f!important}:root.light [fill='#bdccdc']{fill:#35485f}:root.light [stroke='#bdccdc']{stroke:#35485f}
:root.light [style*='color:#30445a']{color:#ccd6e1!important}:root.light [fill='#30445a']{fill:#ccd6e1}:root.light [stroke='#30445a']{stroke:#ccd6e1}
.th-theme{position:fixed;top:12px;right:14px;z-index:9;font:600 12.5px system-ui,sans-serif;color:#f1f5fa;background:#122336;border:1px solid #4a6178;border-radius:999px;padding:6px 12px;cursor:pointer}
:root.light .th-theme{color:#122235;background:#f8fafc;border-color:#9aabbe}
@media print{.th-theme{display:none}}
"""


def theme_script(default="dark"):
    """Head script: the theme the reader chose on the site (localStorage.theme), else the default; then a
    Night / Dawn switch in the corner. The landscape panel stays dark in both themes, like a display."""
    return ("<script>(function(){var r=document.documentElement,d='%s';try{var s=localStorage.theme;"
            "if(s==='light'||s==='dark')d=s}catch(e){}if(d==='light')r.classList.add('light');"
            "document.addEventListener('DOMContentLoaded',function(){var b=document.createElement('button');"
            "b.type='button';b.className='th-theme';b.setAttribute('aria-label','Switch between night and dawn theme');"
            "var n=function(){b.textContent=r.classList.contains('light')?'\\u2600 Dawn':'\\u263e Night'};"
            "b.onclick=function(){var l=r.classList.toggle('light');try{localStorage.theme=l?'light':'dark'}"
            "catch(e){}n()};n();document.body.appendChild(b)})})();</script>" % (
                "light" if default == "light" else "dark"))


def _base_css(theme):
    """(base CSS, theme CSS): the energy page frame with the Night look and the Dawn look, switchable on the page."""
    try:
        from core.validation.energy_show_html import CSS, THEMES
    except Exception:            # pages still render without the energy module
        CSS, THEMES = "body{font:13px system-ui;padding:24px}", {"white": "body{background:#fff;color:#111}"}
    # one page for both themes: the theme CSS closes the style element, adds the switch script, and reopens it, so
    # every page shell gets the switch without a change of its own; --theme white opens in Dawn
    return CSS, NIGHT_CSS + LIGHT_CSS + "</style>" + theme_script("light" if theme == "white" else "dark") + "<style>"


def scale_bar():
    """The temperature scale shared by every chart."""
    return ("<div class='th-scale'><span>%g C</span><i style='background:linear-gradient(90deg,%s)'></i><span>%g C</span>"
            "<span>· dashed levels at 85 and 92 C</span></div>" % (
                T_LO, ",".join("%s %d%%" % (tcolor(T_LO + u * (T_HI - T_LO)), 100 * u) for u, _ in T_STOPS), T_HI))


def _e(x):
    return html.escape(str(x))


def _per(total, n):
    """Ratio of a HeatSpan session total to a goal count; None when undefined."""
    return None if total is None or not n else total / n


def _n(v, f="%.1f"):
    if isinstance(v, str):                 # a label such as "unreliable (coverage 6%)"
        return v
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
    sx, sy, ax = _axes(x0, y0, w, h, 0, dur, lo, hi, "minutes since session start", "hottest sensor C",
                       lambda v: "%g" % round(v / 60, 1))
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'%s>" % (
        W, h + 60, _cursor_attr(x0, y0, w, h, 0, dur, lo, hi, t, y, "min", 60)), ax]
    for wv in d["windows"]:
        if wv.kind not in ("goal", "pause", "idle"):
            continue
        col = {"goal": _outcome_color(wv.success), "pause": BLUE, "idle": GREY}[wv.kind]
        op = {"goal": .22, "pause": .14, "idle": .10}[wv.kind]
        xa, xb = sx(max(wv.start, 0)), sx(min(wv.end, dur))
        tip = "%s %s %.0f to %.0f s" % (wv.id, {True: "successful", False: "not successful"}.get(wv.success, "no verdict"), wv.start, wv.end)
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
    if 92 < hi:
        s.append(_hline(sx, sy, 0, dur, 92, HOT, "92 C", "2 3"))
    if d["baseline_c"] is not None:
        s.append(_hline(sx, sy, 0, dur, d["baseline_c"], GREY, "idle baseline %.1f C" % d["baseline_c"], "2 3"))
    pts = " ".join("%.1f,%.1f" % (sx(a), sy(b)) for a, b in zip(t, y))
    s.append(tgrad("tl", sy) + "<polyline fill='none' stroke='url(#tl)' stroke-width='1.6' points='%s'/>" % pts)
    for m in d["marks"]:
        x = sx(m[0])
        s.append("<line x1='%.1f' x2='%.1f' y1='%d' y2='%d' stroke='%s' stroke-width='1.5'><title>%s</title></line>"
                 "<text x='%.1f' y='%d' font-size='9' fill='%s'>%s</text>" % (
                     x, x, y0, y0 + h, PURPLE, _e("watchdog %s %s" % (m[1], m[2] or "")), x + 2, y0 + h - 4, PURPLE, _e(m[1])))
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
    sx, sy, ax = _axes(x0, y0, w, h, -0.5, len(rows) - 0.5, lo, hi, "model run", "C", lambda v: "")
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'>" % (W, h + 60), ax]
    if stop is not None:
        s.append(_hline(sx, sy, -0.5, len(rows) - 0.5, stop, BAD, "stop %g C" % stop))
    if d["baseline_c"] is not None:
        s.append(_hline(sx, sy, -0.5, len(rows) - 0.5, d["baseline_c"], GREY, "idle baseline", "2 3"))
    for i, r in enumerate(rows):
        x = sx(i)
        s.append("<line x1='%.1f' x2='%.1f' y1='%.1f' y2='%.1f' stroke='currentColor' opacity='.45' stroke-width='3'/>" % (x, x, sy(r["start"]), sy(r["peak"])))
        s.append("<circle cx='%.1f' cy='%.1f' r='4.5' fill='%s'><title>model run %s start %.1f C</title></circle>" % (x, sy(r["start"]), tcolor(r["start"]), r["run"], r["start"]))
        s.append("<circle cx='%.1f' cy='%.1f' r='4.5' fill='%s'><title>model run %s peak %.1f C, headroom %s</title></circle>" % (
            x, sy(r["peak"]), BAD if stop is not None and r["peak"] > stop else tcolor(r["peak"]), r["run"], r["peak"],
            _n(None if stop is None else stop - r["peak"])))
        s.append("<text x='%.1f' y='%d' font-size='9' text-anchor='middle' fill='currentColor' opacity='.7'>%s</text>" % (x, y0 + h + 14, r["run"]))
    s.append("<text x='%d' y='14' font-size='10' fill='currentColor' opacity='.8'>dots coloured by temperature: lower start, upper peak</text>" % (W - 330))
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
    col = tcolor                                     # the landscape map, fixed scale: pages compare by colour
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
                s.append("<text x='%.1f' y='%d' font-size='9' text-anchor='middle' fill='%s'>%.0f</text>" % (x0 + j * cw + cw / 2, y0 + i * ch + 15, ink_on(v), v))
    for j, w in enumerate(windows):
        s.append("<text x='%.1f' y='%d' font-size='9' text-anchor='middle' fill='%s'>%s</text>" % (
            x0 + j * cw + cw / 2, y0 + ch * len(zs) + 14, _outcome_color(w.success), _e(w.id.split(":")[-1])))
    s.append("<text x='%d' y='%d' font-size='10' fill='currentColor' opacity='.7'>colour: the temperature scale (%g to %g C); peaks here %.1f to %.1f C</text>" % (
        x0, y0 + ch * len(zs) + 32, T_LO, T_HI, lo, hi))
    s.append("</svg>")
    return "".join(s)


def laws(results, tl):
    out = []
    for law, rows, err in results:
        if err:
            out.append("<div class='th-law bad'><b title='%s'>%s</b> check could not run: %s</div>" % (
                _e(law["id"]), _e(law.get("plain") or law["id"]), _e(err)))
            continue
        mark, ok, nb, un, note = tl.summary(law, rows or [])
        cls = "bad" if nb else ("ok" if ok else "")
        out.append("<div class='th-law %s'><b title='%s: %s'>%s</b> %s<br><span style='opacity:.7'>%d held, %d failed, %d not checked%s</span></div>" % (
            cls, _e(law["id"]), _e(law.get("rule", "")), _e(law.get("plain") or law["id"]), _e(law.get("says", "")),
            ok, nb, un, (" · worst " + _e(note)) if note else ""))
    return "<div class='th-laws'>%s</div>" % "".join(out)


def _table(head, rows):
    return "<table class='th-t'><tr>%s</tr>%s</table>" % ("".join("<th>%s</th>" % _e(h) for h in head),
                                                       "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in r) for r in rows))


def _table_rows(head, rows, key):
    """A table whose rows carry data-<key>=index (for highlighting from the page script)."""
    return "<table class='th-t'><tr>%s</tr>%s</table>" % ("".join("<th>%s</th>" % _e(h) for h in head), "".join(
        "<tr data-%s='%d'>%s</tr>" % (key, i, "".join("<td>%s</td>" % c for c in r)) for i, r in enumerate(rows)))


def _kpi(label, value, sub="", cls=""):
    t = _defn(label)
    return "<div class='th-k %s'><div class='l'%s>%s</div><div class='v'>%s</div><div class='s'>%s</div></div>" % (
        cls, (" title='%s'" % _e(t)) if t else "", _e(label), _e(value), _e(sub))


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
    return "<div class='th-bar' title='%d successful, %d not successful, %d did not complete'>%s%s%s</div>" % (
        ok, bad, mid, seg(ok, OK), seg(bad, BAD), seg(mid, AMBER))


def _model_card(model, provider, ids):
    from core.validation.thermal_account import exp_range
    return ("<div class='th-model'><span style='opacity:.7;font-size:11px;text-transform:uppercase;letter-spacing:.06em'>"
            "model</span><b>%s</b>%s<span style='opacity:.7;font-size:12px'>runs %s</span></div>" % (
                _e(model or "n/a"), _chip(provider, BLUE), _e(exp_range(ids))))


def window_label(w, attrs):
    if w.kind == "attempt":
        return "attempt %s (id %s, run %s)" % (attrs.get("attempt_number", "?"), w.id.split(":")[-1], attrs.get("run_id", "?"))
    return w.id.replace(":", " ")


def _state(w, attrs):
    if w.kind == "goal" and not attrs.get("completed"):
        return "did not complete"
    return {True: "successful", False: "not successful"}.get(w.success, "no verdict" if w.kind == "goal" else "did not complete")


def _cells(w):
    """The seven thermal cells of a session table row; one unreliable label and blanks under the coverage floor."""
    from core.validation.thermal_account import unreliable
    bad = unreliable(w)
    if bad:      # below the floor: single readings as numbers; exposure and cycling muted, never in a total
        m = lambda s: "<span style='opacity:.45' title='%s, not in any total'>%s</span>" % (_e(bad), s)
        return (_n(w.start_c), _n(w.peak_c), _e(bad), m(_n(w.exposure, "%.2f")), m("%.3f" % (w.cycling_isolated or 0)),
                m("%.3f" % (w.cycling_allocated or 0)), "%.1f" % w.above_s.get("85", 0))
    return (_n(w.start_c), _n(w.peak_c), _n(w.rise_c), _n(w.exposure, "%.2f"), "%.3f" % w.cycling_isolated,
            "%.3f" % w.cycling_allocated, "%.1f" % w.above_s.get("85", 0))


def _shell(title, body, theme="dark"):
    """Full HTML document in the session page's theme and CSS."""
    CSS, theme_css = _base_css(theme)
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>%s</title><style>%s%s%s</style></head>"
            "<body>%s%s</body></html>" % (_e(title), CSS, EXTRA_CSS, theme_css, body, CURSOR_JS))


def _box(title, why, inner):
    return "<div class='th-box'><h3>%s</h3><p class='th-why'>%s</p>%s</div>" % (_e(title), _e(why), inner)


def goal_data(acc, info, goal, results, session):
    """Everything one goal's page and the compare page show; numbers are HeatSpan's (WindowValues, rainflow) or Z, V.

    None when the goal has no window in this session."""
    import heatspan
    gid = "goal:%s" % goal
    wins = {w.id: w for w in info["windows"]}
    vals = {w.id: w for w in acc.windows}
    g, v = wins.get(gid), vals.get(gid)
    if g is None or v is None:
        return None
    goals = sorted((w for w in info["windows"] if w.kind == "goal"), key=lambda w: w.start)
    k = [w.id for w in goals].index(gid)
    prev = goals[k - 1] if k else None
    pv = vals.get(prev.id) if prev else None
    tr = info["trace"]
    sl = tr.slice_time(g.start, g.end)
    swings = []
    for c in heatspan.rainflow(sl):
        if c.weight <= 0:
            continue
        for leg in c.legs:
            swings.append({"t0": float(sl.t[leg.i0]), "t1": float(sl.t[leg.i1]), "y0": float(sl.y[leg.i0]),
                           "y1": float(sl.y[leg.i1]), "range": c.range_c, "n": c.n, "weight": c.weight / len(c.legs)})
    swings.sort(key=lambda s: s["t0"])
    lo, hi = g.start - 30.0, g.end + 60.0
    m = (tr.t >= lo) & (tr.t <= hi)
    attempts = [w for w in info["windows"] if w.kind == "attempt" and w.parent == gid]
    runs = {(w.attrs or {}).get("run_id") for w in attempts} - {None}
    trust = []
    for law, rows, err in results:
        if law.get("scope") == "session":                  # B29: one row per session, keyed by session id
            st = [str(r[3]) for r in rows or [] if str(r[0]) == str(session)]
        else:
            st = [str(r[3]) for r in rows or [] if r[0] in runs]
        if st or err:
            trust.append((law.get("plain") or law["id"], "error" if err else ("fail" if "fail" in st else st[0])))
    pair = (info.get("zv") or {}).get(gid)
    peaks = sorted((vals[w.id].peak_c for w in goals if vals.get(w.id) and vals[w.id].peak_c is not None), reverse=True)
    from core.validation.thermal_account import goal_runs, session_unreliable
    run_s, run_spans = goal_runs(info, gid)
    return {"goal": goal, "session": session, "g": g, "v": v, "attrs": g.attrs or {}, "pair": pair, "prev": prev,
            "pv": pv, "t": tr.t[m].tolist(), "y": tr.y[m].tolist(), "swings": swings, "attempts": attempts,
            "avals": [vals.get(w.id) for w in attempts], "trust": trust, "runs": sorted(runs),
            "baseline_c": info.get("baseline_c"), "baseline_source": info.get("baseline_source"),
            "loaded_idle_c": info.get("loaded_idle_c"),
            "share_teg": None if v.exposure is None or not acc.exposure else v.exposure / acc.exposure,
            "share_tcg": None if not acc.cycling_goals_allocated else v.cycling_allocated / acc.cycling_goals_allocated,
            "rank": (peaks.index(v.peak_c) + 1) if v.peak_c in peaks else None, "n_goals": len(goals),
            "tesg": session_unreliable(acc) or acc.tesg_session, "tcsg": session_unreliable(acc) or acc.tcsg_session, "pop": population(acc, info, session), "run_s": run_s, "run_spans": run_spans, "breached": sorted(set(info.get("breached_runs", [])) & set(runs))}


SIGNATURE = (   # (label, getter, format); the 12 entry signature of the leaderboard notes plus Z, V, coverage
    ("length s", lambda d: d["g"].end - d["g"].start, "%.1f"),
    ("model run s", lambda d: d.get("run_s"), "%.1f"),
    ("waiting outside model runs s", lambda d: None if d.get("run_s") is None else d["g"].end - d["g"].start - d["run_s"], "%.1f"),
    ("start C", lambda d: d["v"].start_c, "%.1f"),
    ("peak C", lambda d: d["v"].peak_c, "%.1f"),
    ("rise C", lambda d: d["v"].rise_c, "%.1f"),
    ("heating rate C/s", lambda d: d["v"].heat_rate_c_s, "%.2f"),
    ("time to peak s", lambda d: d["v"].time_to_peak_s, "%.1f"),
    ("time above 85 C s", lambda d: d["v"].above_s.get("85"), "%.1f"),
    ("time above 92 C s", lambda d: d["v"].above_s.get("92"), "%.1f"),
    ("TEG eq s", lambda d: d["v"].exposure, "%.2f"),
    ("TCG goal alone", lambda d: d["v"].cycling_isolated, "%.3f"),
    ("TCG allocated", lambda d: d["v"].cycling_allocated, "%.3f"),
    ("largest swing C", lambda d: max((s["range"] for s in d["swings"]), default=None), "%.1f"),
    ("attempts", lambda d: d["attrs"].get("attempts"), "%d"),
    ("recovery fall C", lambda d: d["v"].recovery_fall_c, "%.1f"),
    ("Z baseline free", lambda d: d["pair"][0] if d["pair"] else None, "%.3f"),
    ("V valid s", lambda d: d["pair"][1] if d["pair"] else None, "%.1f"),
    ("coverage", lambda d: d["v"].coverage, "%.2f"),
)


SIGDEF = {   # F6: what each signature entry means
    "length s": "From the start of the goal's first attempt to the end of its last attempt.",
    "model run s": "Time inside the harness's run boundaries.",
    "waiting outside model runs s": "Goal time outside model runs (the harness preparing, resting or waiting).",
    "time to peak s": "From the goal's start to its peak.",
    "TEG eq s": DEFS["TEG eq s"], "TCG goal alone": "Thermal cycling counted on the goal's own samples only.",
    "TCG allocated": "The goal's share of the continuous session count, by the allocation rule.",
    "largest swing C": "Range of the largest counted swing in the goal.",
    "recovery fall C": "Fall of the hottest sensor in the 60 s after the goal.",
    "Z baseline free": "Integral of the acceleration factor; with V, gives TEG at any baseline: Z minus AF(Tb) times V.",
    "V valid s": "Seconds of valid readings in the window.", "coverage": DEFS["coverage"],
}


SPOKES = (   # radar spokes: (label, key); values from HeatSpan WindowValues, largest swing from HeatSpan rainflow
    ("start", "start_c"), ("peak", "peak_c"), ("rise", "rise_c"), ("heating rate", "heat_rate_c_s"),
    ("above 85", "above_85_s"), ("above 92", "above_92_s"), ("exposure TEG", "teg"), ("cycling TCG", "tcg"),
    ("largest swing", "swing_c"), ("attempts", "attempts"), ("recovery fall", "recovery_fall_c"),
    ("recovery exp.", "recovery_exp"))


def _recovery_s():
    """HeatSpan's recovery window in seconds, from its own parameter defaults (B27)."""
    from heatspan import params as hp
    return next(v.recovery_s for v in vars(hp).values() if isinstance(v, type) and isinstance(getattr(v, "recovery_s", None), (int, float)))


def _recovery_exp(tr, end):
    """Exposure over (end, end + recovery_s], from HeatSpan's account of one 'other' window; None when unobserved (B27)."""
    import heatspan
    t0, t1 = float(tr.t[0]), float(tr.t[-1])
    hi = min(end + _recovery_s(), t1)
    if hi <= end:
        return None
    acc = heatspan.account(tr, [heatspan.Window("rec", float(end), float(hi), "other")], session=(t0, t1), view=("other",))
    return next((w.exposure for w in acc.windows if w.id == "rec"), None)


def _spoke_values(v, w, tr):
    """Radar values of one goal window: HeatSpan's numbers only (largest swing from its rainflow on the window)."""
    import heatspan
    cyc = [c for c in heatspan.rainflow(tr.slice_time(w.start, w.end)) if c.weight > 0]
    return {"start_c": v.start_c, "peak_c": v.peak_c, "rise_c": v.rise_c, "heat_rate_c_s": v.heat_rate_c_s,
            "above_85_s": v.above_s.get("85"), "above_92_s": v.above_s.get("92"), "teg": v.exposure,
            "tcg": v.cycling_isolated, "swing_c": max((c.range_c for c in cyc), default=None),
            "attempts": (w.attrs or {}).get("attempts"), "recovery_fall_c": v.recovery_fall_c,
            "recovery_exp": _recovery_exp(tr, w.end)}


def population(acc, info, session):
    """{(session, goal window id): spoke values} for every goal of the session: the radar's reference set."""
    vals = {w.id: w for w in acc.windows}
    return {(session, w.id): _spoke_values(vals[w.id], w, info["trace"])
            for w in info["windows"] if w.kind == "goal" and w.id in vals and (vals[w.id].coverage or 0) >= 0.9}


def percentile(x, xs):
    """Mid rank percentile of x among xs (ties count half); None when x or the set is missing."""
    xs = [v for v in xs if v is not None]
    if x is None or not xs:
        return None
    return 100.0 * (sum(1 for v in xs if v < x) + 0.5 * sum(1 for v in xs if v == x)) / len(xs)


def radar(ds, pop, h=360):
    """SVG radar: one spoke per signature entry, each goal's percentile among the population; a gap marks unobserved."""
    import math
    colors = (BLUE, PURPLE)
    cx, cy, r = W / 2, h / 2 + 10, h / 2 - 40
    n = len(SPOKES)
    ang = lambda i: -math.pi / 2 + 2 * math.pi * i / n
    pt = lambda i, p: (cx + r * p / 100 * math.cos(ang(i)), cy + r * p / 100 * math.sin(ang(i)))
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'>" % (W, h + 20)]
    for ring in (25, 50, 75, 100):
        s.append("<polygon points='%s' fill='none' stroke='currentColor' opacity='.15'/>" % " ".join(
            "%.1f,%.1f" % pt(i, ring) for i in range(n)))
    for i, (label, _) in enumerate(SPOKES):
        x, y = pt(i, 100)
        lx, ly = pt(i, 118)
        s.append("<line x1='%.1f' y1='%.1f' x2='%.1f' y2='%.1f' stroke='currentColor' opacity='.2'/>" % (cx, cy, x, y))
        s.append("<text x='%.1f' y='%.1f' font-size='11' text-anchor='middle' fill='currentColor' opacity='.8'>%s</text>" % (
            lx, ly + 4, _e(label)))
    for j, d in enumerate(ds):
        mine = pop.get((d["session"], "goal:%s" % d["goal"]), {})
        pcts = [percentile(mine.get(k), [p.get(k) for p in pop.values()]) for _, k in SPOKES]
        pts = ["%.1f,%.1f" % pt(i, p) for i, p in enumerate(pcts) if p is not None]
        s.append("<polygon points='%s' fill='%s' fill-opacity='.18' stroke='%s' stroke-width='2'%s/>" % (
            " ".join(pts), colors[j], colors[j], "" if j == 0 else " stroke-dasharray='6 3'"))
        for i, p in enumerate(pcts):
            if p is not None:
                x, y = pt(i, p)
                s.append("<circle cx='%.1f' cy='%.1f' r='3' fill='%s'><title>%s: %.0fth percentile</title></circle>" % (
                    x, y, colors[j], _e(SPOKES[i][0]), p))
    s.append("</svg>")
    return "".join(s)


def _radar_box(ds, pop):
    sessions = sorted({k[0] for k in pop})
    return _box("Signature, as percentiles", "Each spoke ranks one entry among the %d goals of session%s %s (outer = "
                "higher than most); the tables give the physical units. A missing point means not observed." % (
                    len(pop), "s" if len(sessions) > 1 else "", ", ".join(map(str, sessions))), radar(ds, pop))


def goal_trace(ds, h=300):
    """SVG of one or two goals on one axis, time from each goal's start; goal band, attempts, levels, counted swings."""
    colors = (BLUE, PURPLE)
    xs = [t - d["g"].start for d in ds for t in d["t"]]
    ys = [y for d in ds for y in d["y"]]
    if not xs:
        return "<p>no samples in the goal window</p>"
    ylo, yhi = min(ys + [d["baseline_c"] or ys[0] for d in ds]) - 2, max(ys + [86.0]) + 2
    x0, y0, w = 60, 20, W - 90
    sx, sy, ax = _axes(x0, y0, w, h, min(xs), max(xs), ylo, yhi, "s from goal start", "hottest sensor C")
    cur = _cursor_attr(x0, y0, w, h, min(xs), max(xs), ylo, yhi, [t - ds[0]["g"].start for t in ds[0]["t"]], ds[0]["y"], "s") if len(ds) == 1 else ""
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg'%s>" % (W, h + 60, cur), ax]
    for i, d in enumerate(ds):
        c, g0 = colors[i], d["g"].start
        if len(ds) == 1:
            s.append("<rect x='%.1f' y='%d' width='%.1f' height='%d' fill='%s' opacity='.08'/>" % (
                sx(0), y0, sx(d["g"].end - g0) - sx(0), h, c))
            for r0, r1 in d.get("run_spans", []):
                s.append("<rect x='%.1f' y='%d' width='%.1f' height='7' fill='%s' opacity='.85'><title>model run %.1f s</title></rect>" % (
                    sx(r0 - g0), y0 + h - 7, max(1.0, sx(r1 - g0) - sx(r0 - g0)), c, r1 - r0))
            for a in d["attempts"][1:]:
                s.append("<line x1='%.1f' x2='%.1f' y1='%d' y2='%d' stroke='%s' stroke-dasharray='3 3' opacity='.6'/>" % (
                    sx(a.start - g0), sx(a.start - g0), y0, y0 + h, AMBER))
        stroke = c
        if len(ds) == 1:                                   # one goal: the trace carries the temperature colours
            s.append(tgrad("gt", sy))
            stroke = "url(#gt)"
        for part, dash in ((lambda t: t <= d["g"].end, ""), (lambda t: t >= d["g"].end, " stroke-dasharray='4 3'")):
            pts = " ".join("%.1f,%.1f" % (sx(t - g0), sy(y)) for t, y in zip(d["t"], d["y"]) if part(t))
            if pts:
                s.append("<polyline points='%s' fill='none' stroke='%s' stroke-width='1.7'%s/>" % (pts, stroke, dash))
        for k, sw in enumerate(d["swings"]):            # every counted swing; under 10 C hidden until its row is clicked
            s.append("<line data-sw='%d' x1='%.1f' y1='%.1f' x2='%.1f' y2='%.1f' stroke='%s' stroke-width='3' opacity='%s'/>" % (
                k if len(ds) == 1 else -1, sx(sw["t0"] - g0), sy(sw["y0"]), sx(sw["t1"] - g0), sy(sw["y1"]), BAD if i == 0 else AMBER,
                ".55" if sw["range"] >= 10 else "0"))
        s.append("<line x1='%.1f' x2='%.1f' y1='%d' y2='%d' stroke='%s' opacity='.7'/>" % (
            sx(d["g"].end - g0), sx(d["g"].end - g0), y0, y0 + h, c))
    for lvl, col in ((85.0, AMBER), (92.0, HOT)):
        if lvl <= yhi:
            s.append(_hline(sx, sy, min(xs), max(xs), lvl, col, "%g C" % lvl))
    b = ds[0]["baseline_c"]
    if b is not None and ylo <= b <= yhi:
        s.append(_hline(sx, sy, min(xs), max(xs), b, GREY, "baseline %g C" % b, "2 3"))
    s.append("</svg>")
    return "".join(s)


def _goal_head(d):
    a = d["attrs"]
    verdict = {True: "successful", False: "not successful", None: "no verdict"}[d["g"].success]
    return ("<div class='th-model'><b>goal %s</b>%s%s%s%s<span>%s · %s</span>%s%s</div>" % (
        _e(d["goal"]), _chip(a.get("task") or "task n/a"), _chip(a.get("category") or "", CAT.get(a.get("category"))),
        _chip(a.get("difficulty") or "", DIFF.get(a.get("difficulty"))), _chip("session %s" % d["session"]),
        _e(a.get("model") or "model n/a"), _e(a.get("provider") or "engine n/a"), _chip("completed" if a.get("completed") else "not completed"),
        _chip(verdict, _outcome_color(d["g"].success))))


def render_goal(d, header, theme="dark"):
    """One goal's page: signature tiles, trace with counted swings, context, swings, attempts, trust, session line."""
    v, g = d["v"], d["g"]
    title = "Thermal view of goal %s" % d["goal"]
    from core.validation.thermal_account import unreliable, COVERAGE_FLOOR
    if unreliable(v):    # master 2026-12-28: single readings shown; exposure and cycling muted with the coverage
        bad = unreliable(v)
        row = lambda k, x, mute=False: "<tr><td style='padding:4px 14px 4px 0'>%s</td><td style='padding:4px 0;%s'>%s</td></tr>" % (
            _e(k), "opacity:.45" if mute else "font-weight:600", _e(x))
        tbl = "<table>%s</table>" % "".join([
            row("start C", _n(v.start_c)), row("peak C", _n(v.peak_c)),
            row("above 85 / 92 C s", "%s / %s" % (_n(v.above_s.get("85")), _n(v.above_s.get("92")))),
            row("TEG eq s (not in any total)", _n(v.exposure, "%.2f"), True),
            row("TCG eq cycles (not in any total)", "%.3f" % (v.cycling_isolated or 0), True)])
        return _shell(title, "<h1>%s</h1><p style='opacity:.7;font-size:12px'>%s</p>%s%s" % (
            _e(title), _e(header), _goal_head(d), _box("Thermal values", "", "<p><b>%s</b>: below the %.0f %% coverage floor. "
            "Start, peak and time above the levels are single valid readings and are shown. Exposure and cycling are shown "
            "muted and are left out of every total and ranking. Rise, heating rate and recovery are not shown.</p>%s"
            % (_e(bad), 100 * COVERAGE_FLOOR, tbl))), theme)
    runs_txt = ", ".join(map(str, d.get("runs") or [])) or "n/a"
    b = ["<h1>%s</h1>" % _e(title), "<p style='opacity:.7;font-family:ui-monospace,monospace;font-size:12px'>%s</p>" % _e(header),
         crumbs([("machine index", "index.html"), ("session %s" % d["session"], "thermal_session_%s.html" % d["session"]),
                 ("goal %s" % d["goal"], None), ("attempts %s" % ", ".join(w.id.split(":", 1)[-1] for w in d["attempts"]) if d["attempts"] else "attempts n/a", None),
                 ("model runs %s" % runs_txt, None)]),
         _goal_head(d)] + ([("<p style='color:#ef4b55'><b>stop_breached</b>: run %s reached its stop level</p>"
                            % ", ".join(map(str, d["breached"])))] if d.get("breached") else [])
    k = [_kpi("peak C", _n(v.peak_c), "start %s, rise %s" % (_n(v.start_c), _n(v.rise_c)),
              "bad" if (v.peak_c or 0) >= 92 else ("warn" if (v.peak_c or 0) >= 85 else "")),
         _kpi("TEG eq s", _n(v.exposure, "%.2f"), "baseline %s C" % _n(d["baseline_c"])),
         _kpi("TCG eq cycles", "%.3f" % v.cycling_isolated, "allocated %.3f" % v.cycling_allocated),
         _kpi("heating rate C/s", _n(v.heat_rate_c_s, "%.2f"), "largest 5 s rise / 5"),
         _kpi("above 85 / 92 C s", "%s / %s" % (_n(v.above_s.get("85")), _n(v.above_s.get("92"))), ""),
         _kpi("in its session", "rank %s of %d" % (_n(d["rank"], "%d"), d["n_goals"]),
              "%s of TEG" % ("n/a" if d["share_teg"] is None else "%.1f %%" % (100 * d["share_teg"])))]
    b.append("<div class='th-grid'>%s</div>" % "".join(k))
    b.append(_box("Temperature of the goal", "30 s before to 60 s after (dashed after the goal); shaded: the goal; bottom bar: model runs, the rest of the goal is waiting outside model runs; dashed: later "
                  "attempts; thick: swings of 10 C or more counted in thermal cycling (TCG). Move the pointer over the chart for time and temperature.", goal_trace([d]) + scale_bar()))
    b.append(_radar_box([d], d["pop"]))
    b.append(_box("Thermal signature", "Stress indicators of the goal, from HeatSpan; they describe temperature, thermal exposure and thermal cycling and do not estimate damage or lifetime. Z and V give TEG at any baseline: Z minus AF(Tb) times V.",
                  _table(("measure", "value"), [("<span title='%s'>%s</span>" % (_e(SIGDEF.get(l, "")), _e(l)) if SIGDEF.get(l) else _e(l), _n(f(d), fmt)) for l, f, fmt in SIGNATURE])
                  + verify_line("every value above:", "the thermal export of session %s (goals.csv with one row per goal, temps.csv and windows.csv) lets <code>heatspan report</code> recompute TEG and TCG from the readings." % _e(d["session"]))))
    p, pv = d["prev"], d["pv"]
    b.append(_box("Context", "Start temperature alone is not enough; the previous goal predicts the peak better.",
                  _table(("context", "value"), [
                      ("previous goal", ("<a href='thermal_goal_%s.html'>goal %s</a>" % (_e(p.id.split(":", 1)[1]), _e(p.id.split(":", 1)[1]))) if p else "none (first of the session)"),
                      ("previous peak C", _n(pv.peak_c) if pv else "n/a"),
                      ("previous length s", _n(p.end - p.start) if p else "n/a"),
                      ("pause before this goal s", _n(g.start - p.end) if p else "n/a"),
                      ("idle under load C (shown only)", _n(d["loaded_idle_c"])),
                      ("baseline", _e("%s C, %s" % (_n(d["baseline_c"]), d["baseline_source"])))])))
    tot = sum(s["weight"] for s in d["swings"])
    b.append(_box("Swings counted in TCG", "HeatSpan rainflow (ASTM E1049) on the goal window; weight n (range/10)^2, "
                  "ranges under 5 C ignored. Sum %.3f, TCG goal alone %.3f." % (tot, v.cycling_isolated),
                  _table_rows(("from s", "to s", "from C", "to C", "range C", "count", "weight"),
                              [("%.1f" % (s["t0"] - g.start), "%.1f" % (s["t1"] - g.start), "%.1f" % s["y0"], "%.1f" % s["y1"],
                                "%.1f" % s["range"], "%g" % s["n"], "%.3f" % s["weight"]) for s in d["swings"]], "sw")
                  + "<p class='th-note'>Click a row to highlight that swing on the trace above.</p>"))
    b.append(_box("Attempts", "", _table(
        ("attempt", "run", "start C", "peak C", "rise C", "TEG eq s", "TCG alone", "s >85 C"),
        [(_e(w.id.split(":", 1)[1]), _e((w.attrs or {}).get("run_id")), _n(x and x.start_c), _n(x and x.peak_c),
          _n(x and x.rise_c), _n(x and x.exposure, "%.2f"), _n(x and x.cycling_isolated, "%.3f"),
          _n(x and x.above_s.get("85"))) for w, x in zip(d["attempts"], d["avals"])])))
    b.append(_box("Measurement checks on this goal's model runs (%s)" % ", ".join(map(str, d["runs"])),
                  "Checks of the recording (temperature, clocks, levels); a failed check flags the run for reading, it does not change a value.",
                  "<div class='th-laws'>%s</div>" % "".join(
                      "<div class='th-law %s'><b>%s</b> %s</div>" % ("ok" if st == "hold" else ("bad" if st in ("fail", "error") else ""),
                                                                    _e(lid), _e({"hold": "held", "fail": "failed"}.get(st, st))) for lid, st in d["trust"])))
    b.append("<p style='opacity:.7;font-size:12px'>session %s: TESG %s, TCSG %s · this goal %s of the session's TEG, %s "
             "of its allocated goal TCG</p>" % (
                 _e(d["session"]), _n(d["tesg"], "%.2f"), _n(d["tcsg"], "%.3f"),
                 "n/a" if d["share_teg"] is None else "%.1f %%" % (100 * d["share_teg"]),
                 "n/a" if d["share_tcg"] is None else "%.1f %%" % (100 * d["share_tcg"])))
    b.append(designer_note())
    return _shell(title, "".join(b), theme)


def compare_rows(a, b):
    """(label, value A, value B, B / A) for the signature."""
    out = []
    from core.validation.thermal_account import unreliable
    ua, ub = unreliable(a["v"]), unreliable(b["v"])
    for label, f, fmt in SIGNATURE:
        x, y = f(a), f(b)
        keep = label in ("length s", "model run s", "waiting outside model runs s", "attempts", "coverage")
        sa = _n(x, fmt) if keep or not ua else ua
        sb = _n(y, fmt) if keep or not ub else ub
        r = "n/a" if (ua or ub) and not keep or x in (None, 0) or y is None else "%.2f" % (y / x)
        out.append((label, sa, sb, r))
    return out


def render_compare(a, b, header, theme="dark"):
    """Two goals on one axis (time from each goal's start) and their signatures side by side, with B / A."""
    title = "Thermal comparison of goals %s and %s" % (a["goal"], b["goal"])
    body = ["<h1>%s</h1>" % _e(title), "<p style='opacity:.7;font-family:ui-monospace,monospace;font-size:12px'>%s</p>" % _e(header),
            "<p>A (blue)</p>", _goal_head(a), "<p>B (purple)</p>", _goal_head(b),
            _radar_box([a, b], {**a["pop"], **b["pop"]}),
            _box("Both goals", "Time from each goal's start; vertical lines: each goal's end; thick: swings of 10 C or more "
                 "counted in TCG.", goal_trace([a, b])),
            _box("Signatures", "B / A is a plain ratio; repeat spread of one goal is large (TEG about 34 %, TCG about "
                 "22 % median), so one pair illustrates, it never ranks.",
                 _table(("measure", "A goal %s" % a["goal"], "B goal %s" % b["goal"], "B / A"), compare_rows(a, b)))]
    for d, name in ((a, "A"), (b, "B")):
        if d["baseline_c"] is None:
            body.append("<p style='opacity:.7;font-size:12px'>%s: %s; Z and V are shown so TEG can be computed at any "
                        "baseline.</p>" % (name, _e(d["baseline_source"])))
    return _shell(title, "".join(body), theme)


def render(d, theme="dark"):
    """The page. d: session, store, catalog, acc (HeatSpan Account or None), info, runs, results, tl, levels, marks."""
    CSS, theme_css = _base_css(theme)
    acc, info, tl = d["acc"], d["info"], d["tl"]
    wattrs = {w.id: w.attrs for w in info.get("windows", [])}
    title = "Thermal view of session %s" % d["session"]
    b = ["<h1>%s</h1>" % _e(title),
         crumbs([("machine index", "index.html"), ("session %s" % d["session"], None),
                 ("%d goals" % len([w for w in info.get("windows", []) if w.kind == "goal"]), None),
                 ("model runs %s" % ("%s to %s" % (min(r["run"] for r in d["runs"]), max(r["run"] for r in d["runs"])) if d.get("runs") else "none"), None)]),
         "<p style='opacity:.7;font-family:ui-monospace,monospace;font-size:12px'>%s</p>" % " · ".join(_e(x) for x in (
             [d.get("header") or "%s · %s" % (d["store"], d["catalog"])]
             + ([] if acc is None else ["HeatSpan %s" % acc.version, "params %s" % acc.params_hash[:16]])
             + ["baseline %s C (%s)" % (_n(info.get("baseline_c")), (info.get("baseline_source") or "").split(";")[0])]))]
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
    if acc is not None:
        from core.validation.thermal_account import session_unreliable
        sbad = session_unreliable(acc)
        if sbad:                              # the session totals are replaced by one label
            k = [_kpi("heat cost of this session", sbad, "a goal is under the 0.9 coverage floor; no session total "
                      "is shown", "warn")]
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
              _kpi("successful", "%d" % sm["correct"], "verified by the goal's check (EPSG)", "ok" if sm["correct"] else ""),
              _kpi("not successful", "%d" % sm["wrong"], "completed, verdict not successful", "warn" if sm["wrong"] else "ok"),
              _kpi("did not complete", "%d" % sm["failed_midway"], "no answer came back (EPG only)",
                   "warn" if sm["failed_midway"] else "ok"),
              _kpi("attempts", "%d" % sm["attempts"], "%d retries" % sm["retries"])]
        b.append("<div class='th-box'><h3>Session summary</h3><div class='th-grid'>%s</div>%s%s</div>" % (
            "".join(st),
            "".join(_model_card(m, pv, ids) for m, pv, ids in sm.get("models", [])),
            _table(("task", "category", "type", "difficulty", "goals", "outcome", "successful", "not successful", "did not complete", "retries"),
                   [(_e(t or "n/a"), _chip(c), _e(ty or ""), _chip(df, DIFF.get(str(df), GREY)), n, _outcome_bar(n, ok, bad, n - cp),
                     "<span style='color:%s'>%d</span>" % (OK, ok), _cnt(bad, BAD), _cnt(n - cp, AMBER), _cnt(rt, AMBER))
                    for (t, c, ty, df), (n, cp, ok, bad, rt) in sm["kinds"]]) if sm["kinds"] else ""))
    b.append("<div class='th-grid'>%s</div>" % "".join(k))
    box = lambda h, why, body: "<div class='th-box'><h3>%s</h3><div class='th-why'>%s</div>%s</div>" % (h, why, body)
    if acc is not None:
        b.append(box("Session timeline", "Hottest valid sensor (HeatSpan trace), coloured by temperature. Bands: goals green "
                     "(successful), salmon (not successful), amber (no verdict); pauses blue; idle slate. Dashed: stop and start levels, "
                     "85 and 92 C, idle baseline. Violet: watchdog marks.", timeline(d) + scale_bar()))
        gp, span = goal_profiles(d)
        land = landscape(gp, "land-goals", link="thermal_goal_%s.html" if d.get("goal_links") else None, what="goal",
                         xlabel="time from each goal's start, 0 to %.0f s" % span)
        if land:
            b.append(box("Goals as a landscape", "Every goal of the session from its own start, in order (first at the back). "
                         "The same readings as the timeline, arranged so goals compare; 3D turns slowly, drag to turn, 2D is flat.",
                         land))
    b.append(box("Start and peak of every model run", "Lower dot: hottest sensor at the model run's start; upper dot: its peak, both coloured by "
                 "temperature. The gap to the stop line is the headroom; rising start dots are heat inherited from the run before.", dumbbell(d)))
    if acc is not None:
        goals = [w for w in acc.windows if w.kind == "goal"]
        b.append(box("Thermal exposure (TEG) per goal", "Arrhenius equivalent seconds above the idle baseline, per goal window.",
                     bars([(w.id.split(":")[-1], [w.exposure], [_outcome_color(w.success)],
                            "%s TEG %s eq s" % (w.id, _n(w.exposure, "%.2f"))) for w in goals], "TEG eq s")))
        b.append(box("Thermal cycling (TCG) per goal", "Counted alone on the goal's own samples, and allocated from the continuous "
                     "session count (rule: %s)." % _e(acc.policy),
                     bars([(w.id.split(":")[-1], [w.cycling_isolated, w.cycling_allocated], [BLUE, OK],
                            ["%s alone %.3f" % (w.id, w.cycling_isolated), "%s allocated %.3f" % (w.id, w.cycling_allocated)])
                           for w in goals], "TCG eq cycles", [("TCG alone", BLUE), ("TCG allocated", OK)])))
        b.append(box("TCG budget", "Both bars add up to the continuous count. Counting goals alone loses the reset and the "
                     "cycling outside goals.", budget(acc)))
        b.append(box("Sensors per goal", "Peak of every sensor in every goal window, on the temperature scale (display only; "
                     "HeatSpan uses the hottest valid sensor at each instant).", zones(d)))
        b.append(box("By goal and attempt", "", _table(
            ("window", "outcome", "start C", "peak C", "rise C", "TEG eq s", "TCG alone", "TCG allocated", "s >85 C", "coverage", "note"),
            [((("<a href='thermal_goal_%s.html'>%s</a>" % (_e(w.id.split(":", 1)[1]), _e(window_label(w, wattrs.get(w.id, {})))))
               if d.get("goal_links") else _e(window_label(w, wattrs.get(w.id, {})))) if w.kind == "goal"
              else "&nbsp;&nbsp;" + _e(window_label(w, wattrs.get(w.id, {}))),
              _state(w, wattrs.get(w.id, {})), *_cells(w),
              _n(w.coverage, "%.2f"), _e(w.reason)) for w in acc.windows if w.kind in ("goal", "attempt")])
            + verify_line("this table:", "the thermal export of session %s holds goals.csv (one row per goal, these columns), temps.csv and windows.csv, from which <code>heatspan report</code> recomputes TEG and TCG." % _e(d["session"]))))
    else:
        b.append(box("Heat cost", "", "<p>%s</p>" % _e(info.get("baseline_source", ""))))
    b.append(box("Measurement checks per model run", "", _table(
        ("run", "start C", "peak C", "stop C", "headroom C", "throttle s", "min clock MHz", "min margin C", "levels"),
        [(r["run"], _n(r["start"]), _n(r["peak"]), _n(r["stop"]), _n(None if r["peak"] is None or r["stop"] is None else r["stop"] - r["peak"]),
          _n(None if r["throttle_ns"] is None else r["throttle_ns"] / 1e9, "%.3f"), _n(r["clock"], "%.0f"), _n(r["margin"], "%.0f"), _e(r["levels"]) + ("" if r["peak"] is None or r["stop"] is None
          or r["peak"] < r["stop"] else " · <b style='color:%s'>stop level reached</b>" % BAD)) for r in runs])))
    b.append(notes_box(d["results"], tl, box))
    b.append(box("All checks", "Measurement checks of the recording and accounting checks of HeatSpan. A failed check marks rows "
                 "to read with care; it does not change any value on this page.", laws(d["results"], tl)))
    b.append(designer_note())
    notes = ["platform %s" % x for x in d.get("platforms", [])] + list(info.get("notes", [])) + d.get("extra_notes", [])
    b.append("<p style='opacity:.7;font-size:12px'>%s</p>" % "<br>".join(_e(n) for n in notes))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>%s</title><style>%s%s%s</style></head>"
            "<body>%s%s</body></html>" % (_e(title), CSS, EXTRA_CSS, theme_css, "".join(b), CURSOR_JS))


def failed_checks(results, tl):
    """(labels of the checks that failed, number of checks that ran): each check counts once, however many of its
    run rows failed. The label is the catalog's plain label (its id when it has none)."""
    ran = [(law, rows) for law, rows, err in results if rows and not err]
    return [law.get("plain") or law["id"] for law, rows in ran if tl.summary(law, rows)[2]], len(ran)


def _failed_cell(bad, total):
    """Cell of the failed checks column: none, or N of M with the labels on hover."""
    if not bad:
        return "<span style='color:%s' title='every check that ran held'>none</span>" % OK
    return "<span style='color:%s' title='%s'>%d of %d</span>" % (GREY, _e(", ".join(bad)), len(bad), total)


def failed_laws(results, tl):
    """[(law, worst row note)] of the checks that failed in these results, each check once."""
    out = []
    for law, rows, err in results:
        if rows and not err:
            s = tl.summary(law, rows)
            if s[2]:
                out.append((law, s[4]))
    return out


def _notes_cell(fails, page):
    """Index cell: what failed in plain words, linked to the session's notes; none when every check held."""
    if not fails:
        return "<span style='color:%s'>none</span>" % OK
    return "<a href='%s#notes' style='color:%s'>%s</a>" % (
        _e(page), GREY, _e(" · ".join(law.get("failed") or law.get("plain") or law["id"] for law, _ in fails)))


def notes_box(results, tl, box):
    """Session page: each failed check with its measured value against the limit and its effect on results."""
    fails = failed_laws(results, tl)
    ran = sum(1 for _, rows, err in results if rows and not err)
    items = "".join("<div class='th-law bad'><b title='%s: %s'>%s</b> %s<br><span style='opacity:.8'>measured %s</span><br><span>Effect on results: %s</span></div>" % (
        _e(law["id"]), _e(law.get("rule", "")), _e(law.get("plain") or law["id"]), _e(law.get("says", "")),
        _e(note or "n/a"), _e(law.get("effect") or "not described")) for law, note in fails)
    n = ran - len(fails)
    held = "Every check that ran held." if not fails else "%d other check%s held." % (n, "" if n == 1 else "s")
    return box("Measurement notes", "HotGoals' own quality checks of the recording and the runs, not an external standard; hover a name for its exact rule. A note marks values to read with care; it changes no value.",
               "<span id='notes'></span><div class='th-laws'>%s</div><p class='th-note'>%s</p>" % (items, held))


def _index_row(r, tl):
    """One index row: who and what ran, the heat cost, the peak, and which checks failed."""
    acc, info, sm = r["acc"], r["info"], (r["info"] or {}).get("summary") or {}
    labels = sorted({p["label"] for p in (r.get("plat") or {}).values()}) or ["n/a"]
    models = ", ".join(m or "n/a" for m, _, _ in sm.get("models", [])) or "n/a"
    peaks = [l for law, rows, _ in r["results"] if law["id"] == "peak_below_stop" for _, l, _, _, _ in rows or [] if l is not None]
    bad, total = failed_checks(r["results"], tl)
    from core.validation.thermal_account import session_unreliable
    sbad = session_unreliable(acc)
    g = lambda name, f="%.2f": sbad or (_n(getattr(acc, name, None), f) if acc is not None else "n/a")
    return ("<a href='%s'>%s</a>" % (_e(r["page"]), _e(r["session"])), _e(", ".join(labels)), _e(models),
            "%.0f" % (sm.get("recorded_s", 0) / 60), sm.get("goals", 0), sm.get("completed", 0), sm.get("correct", 0),
            sm.get("failed_midway", 0), sm.get("retries", 0), g("exposure", "%.1f"), g("cycling"), g("tesg_session", "%.1f"),
            g("tcsg_session"), _n(max(peaks) if peaks else None), "n/a" if acc is None else "%.0f" % acc.above_s.get("85", 0),
            _notes_cell(failed_laws(r["results"], tl), r["page"]))


def ridges(profiles, h=None, link="thermal_session_%s.html", what="session", xlabel=""):
    """Flat landscape: one ridge per row (hottest sensor, binned), first row at the back, drawn obliquely and coloured
    by temperature. profiles: [(label, [temperature or None, ...]), ...]."""
    rows = [(sid, p) for sid, p in profiles if p and any(v is not None for v in p)]
    if not rows:
        return ""
    n, bins = len(rows), max(len(p) for _, p in rows)
    dy = 14 if n < 40 else 9
    h = h or 60 + n * dy + 90
    x0, x1, amp = 70, W - 40, 80
    s = ["<svg viewBox='0 0 %d %d' width='100%%' xmlns='http://www.w3.org/2000/svg' style='background:#07111d;border-radius:10px'>" % (W, h)]
    for i, (sid, p) in enumerate(rows):
        base, sk = 40 + amp + i * dy, (n - i) * 2.2
        X = lambda j: x0 + sk + j / max(1, bins - 1) * (x1 - x0 - 2.2 * n)
        Y = lambda c: base - max(0.0, (c - T_LO) / (T_HI - T_LO)) * amp
        pts = [(X(j), Y(c)) for j, c in enumerate(p) if c is not None]
        if len(pts) < 2:
            continue
        s.append("<polygon points='%.1f,%.1f %s %.1f,%.1f' fill='#07111d'/>" % (
            pts[0][0], base, " ".join("%.1f,%.1f" % q for q in pts), pts[-1][0], base))
        prev = None
        for j, c in enumerate(p):
            if c is None:
                prev = None
                continue
            if prev is not None:
                s.append("<line x1='%.1f' y1='%.1f' x2='%.1f' y2='%.1f' stroke='%s' stroke-width='1.2'/>" % (
                    X(prev[0]), Y(prev[1]), X(j), Y(c), tcolor((c + prev[1]) / 2)))
            prev = (j, c)
        lab = _e(sid) if not link else "<a href='%s'>%s</a>" % (_e(link % sid), _e(sid))
        s.append("<text x='%.1f' y='%.1f' font-size='9' text-anchor='end' fill='#bdccdc'>%s</text>" % (x0 + sk - 6, base, lab))
    s.append("<text x='%d' y='%d' font-size='10' fill='#bdccdc'>one ridge per %s, first at the back; height and colour: hottest sensor (%g to %g C)%s</text>" % (
        x0, h - 12, _e(what), T_LO, T_HI, (" · " + _e(xlabel)) if xlabel else ""))
    s.append("</svg>")
    return "".join(s)


_L3D = """
(function(){var host=document.getElementById('%(id)s');if(!host)return;var D=JSON.parse(host.getAttribute('data-l'));
var cv=host.querySelector('canvas'),g=cv.getContext('2d'),ang=-0.6,tilt=0.42,drag=null,LO=%(lo)g,HI=%(hi)g,S=%(stops)s;
var still=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function col(t){var u=Math.max(0,Math.min(1,(t-LO)/(HI-LO))),k=1;while(k<S.length-1&&u>S[k][0])k++;var a=S[k-1],b=S[k],w=(u-a[0])/((b[0]-a[0])||1);
return 'rgb('+[0,1,2].map(function(i){return Math.round(a[1][i]+(b[1][i]-a[1][i])*w)}).join(',')+')'}
function draw(){var W=cv.width=cv.clientWidth*devicePixelRatio,H=cv.height=cv.clientHeight*devicePixelRatio;g.setTransform(1,0,0,1,0,0);
g.fillStyle='#07111d';g.fillRect(0,0,W,H);var n=D.r.length,ca=Math.cos(ang),sa=Math.sin(ang),sc=Math.min(W*0.36,H*0.62);
function P(x,z,y){var X=x*ca-z*sa,Z=x*sa+z*ca;return[W/2+X*sc,H*0.66+(Z*Math.sin(tilt)-y*Math.cos(tilt))*sc,Z]}
var order=D.r.map(function(r,i){return i});var zc=function(i){return (i/(Math.max(1,n-1))-0.5)*1.5};
order.sort(function(a,b){return P(0,zc(a),0)[2]-P(0,zc(b),0)[2]});   /* far rows first */
order.forEach(function(i){var p=D.r[i][1],m=p.length,z=zc(i),pts=[];for(var j=0;j<m;j++){if(p[j]==null){pts.push(null);continue}
pts.push(P((j/Math.max(1,m-1)-0.5)*2,z,Math.max(0,(p[j]-LO)/(HI-LO))*0.75))}
var f=pts.filter(Boolean);if(f.length<2)return;var j0=p.findIndex(function(v){return v!=null}),j1=m-1;while(j1>0&&p[j1]==null)j1--;
var b0=P((j0/Math.max(1,m-1)-0.5)*2,z,0),b1=P((j1/Math.max(1,m-1)-0.5)*2,z,0);g.beginPath();g.moveTo(b0[0],b0[1]);f.forEach(function(q){g.lineTo(q[0],q[1])});
g.lineTo(b1[0],b1[1]);g.closePath();var hi=f.reduce(function(a,q){return Math.min(a,q[1])},1e9),gr=g.createLinearGradient(0,hi,0,b0[1]);gr.addColorStop(0,'rgba(105,220,211,.16)');gr.addColorStop(1,'rgba(7,17,29,.96)');g.fillStyle='#07111d';g.fill();g.fillStyle=gr;g.fill();g.lineWidth=1.6*devicePixelRatio;
for(var j=1;j<m;j++){if(!pts[j]||!pts[j-1])continue;g.strokeStyle=col((p[j]+p[j-1])/2);g.beginPath();g.moveTo(pts[j-1][0],pts[j-1][1]);g.lineTo(pts[j][0],pts[j][1]);g.stroke()}});}
function tick(){if(!drag&&!still&&host.classList.contains('d3')){ang+=0.0025}if(host.classList.contains('d3'))draw();requestAnimationFrame(tick)}
cv.addEventListener('pointerdown',function(e){drag=e.clientX;cv.setPointerCapture(e.pointerId)});
cv.addEventListener('pointermove',function(e){if(drag!=null){ang+=(e.clientX-drag)*0.01;drag=e.clientX}});
cv.addEventListener('pointerup',function(){drag=null});
host.querySelectorAll('button').forEach(function(b){b.onclick=function(){host.classList.toggle('d3',b.dataset.v=='3d');
host.querySelectorAll('button').forEach(function(x){x.className=x===b?'on':''})}});requestAnimationFrame(tick);})();
"""
LAND_CSS = """
.th-land{position:relative}.th-land canvas{display:none;width:100%;height:480px;border-radius:10px;cursor:grab}
.th-land.d3 canvas{display:block}.th-land.d3 svg{display:none}
.th-land .sw{position:absolute;top:8px;right:8px;z-index:2;display:flex;border:1px solid #4a6178;border-radius:8px;overflow:hidden}
.th-land .sw button{background:rgba(7,17,29,.8);color:#bdccdc;border:0;padding:5px 11px;font:600 12px system-ui;cursor:pointer}
.th-land .sw button.on{background:#69dcd3;color:#07111d}
"""


def landscape(profiles, lid, link="thermal_session_%s.html", what="session", xlabel=""):
    """The rows as a landscape with a 2D / 3D switch: the flat ridges, and the same data as a 3D surface that turns
    slowly (drag to turn; still under reduced motion). Self contained: no network, no library."""
    flat = ridges(profiles, link=link, what=what, xlabel=xlabel)
    if not flat:
        return ""
    import json
    data = {"r": [[str(k), p] for k, p in profiles if p and any(v is not None for v in p)]}
    js = _L3D % {"id": lid, "lo": T_LO, "hi": T_HI, "stops": json.dumps([[u, list(c)] for u, c in T_STOPS])}
    return ("<style>%s</style><div class='th-land d3' id='%s' data-l='%s'><div class='sw'><button data-v='2d'>2D</button>"
            "<button data-v='3d' class='on'>3D</button></div><canvas aria-label='3D landscape: drag to turn'></canvas>%s</div>"
            "<script>%s</script>" % (LAND_CSS, _e(lid), _e(json.dumps(data)), flat, js))


def goal_profiles(d, bins=120):
    """Per goal of a session: hottest sensor from the goal's start, in bins of equal seconds (the longest goal sets the
    axis, so lengths compare). [(goal id, [temperature or None, ...]), ...]."""
    t, y = np.asarray(d.get("trace_t") or [], dtype=float), np.asarray(d.get("trace_y") or [], dtype=float)
    goals = sorted((w for w in d.get("windows", []) if w.kind == "goal"), key=lambda w: w.start)
    if len(t) < 2 or not goals:
        return [], 0.0
    span = max(w.end - w.start for w in goals) or 1.0
    out = []
    for w in goals:
        m = (t >= w.start) & (t < w.end) & np.isfinite(y)
        row = [None] * bins
        for tt, v in zip(t[m], y[m]):
            k = min(bins - 1, int((tt - w.start) / span * bins))
            row[k] = float(v) if row[k] is None or v > row[k] else row[k]
        out.append((w.id.split(":", 1)[-1], [None if v is None else round(v, 1) for v in row]))
    return out, span


def render_index(rows, tl, theme="dark", header="", profiles=None):
    """index.html for alems show thermal --all: one row per session, linked to its page; with profiles, the sessions
    as a landscape above the table."""
    CSS, theme_css = _base_css(theme)
    head = ("session", "machine", "model", "min", "goals", "completed", "successful", "did not complete", "retries",
            "TEG eq s", "TCG", "TESG", "TCSG", "peak C", "s >85 C", "measurement notes")
    land = landscape(profiles or [], "land-sessions")
    body = ("<h1>Thermal sessions</h1><p style='opacity:.7;font-family:ui-monospace,monospace;font-size:12px'>%s · %d sessions"
            "</p>%s<div class='th-box'>%s</div><p class='th-note'>Thermal exposure (TEG) and thermal cycling (TCG) from HeatSpan; "
            "TESG and TCSG per successful goal; peak is the hottest reading inside model runs. Measurement notes name what our "
            "own quality checks of the recording and the runs found in the session; open a note for the measured value, "
            "the limit and the effect on results. A note marks values to read with care; it does not change "
            "any value. These are stress indicators and do not estimate damage or lifetime.</p>" % (
                _e(header), len(rows), ("<div class='th-box'>%s</div>" % land) if land else "",
                _table(head, [r if isinstance(r, (list, tuple)) else _index_row(r, tl) for r in rows])))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Thermal sessions</title><style>%s%s%s</style></head>"
            "<body>%s</body></html>" % (CSS, EXTRA_CSS, theme_css, body))


def profile(info, bins=160):
    """Hottest sensor of a session in equal time bins (the maximum of each bin), for the landscape of the index."""
    t, y = np.asarray((info or {}).get("trace_t") or [], dtype=float), np.asarray((info or {}).get("trace_y") or [], dtype=float)
    if len(t) < 2:
        return []
    edges = np.linspace(t[0], t[-1], bins + 1)
    idx = np.clip(np.searchsorted(edges, t, side="right") - 1, 0, bins - 1)
    out = [None] * bins
    for i, v in zip(idx, y):
        if np.isfinite(v) and (out[i] is None or v > out[i]):
            out[i] = float(v)
    return [None if v is None else round(v, 1) for v in out]


def board_totals(rows, tl, header):
    """board.json of one machine's --all run: its totals, for the leaderboard index over machines."""
    sms = [(r["info"] or {}).get("summary") or {} for r in rows]
    peaks = [l for r in rows for law, rws, _ in r["results"] if law["id"] == "peak_below_stop"
             for _, l, _, _, _ in rws or [] if l is not None]
    labels = sorted({p["label"] for r in rows for p in (r.get("plat") or {}).values()})
    per = [failed_checks(r["results"], tl) for r in rows]
    tally = {}
    for bad, _ in per:
        for k in bad:
            tally[k] = tally.get(k, 0) + 1
    add = lambda k: sum(sm.get(k, 0) or 0 for sm in sms)
    return {"header": header, "machines": labels, "sessions": len(rows), "goals": add("goals"),
            "completed": add("completed"), "correct": add("correct"), "failed_midway": add("failed_midway"),
            "retries": add("retries"), "peak_c": max(peaks) if peaks else None,
            "sessions_with_failed_check": sum(1 for bad, _ in per if bad), "checks_failed": tally}


def _board_checks_cell(b):
    """Machine row: sessions with at least one failed check, the checks and their session counts on hover."""
    if "sessions_with_failed_check" not in b:
        return "n/a"
    n, tally = b["sessions_with_failed_check"], b.get("checks_failed") or {}
    if not n:
        return "<span style='color:%s'>none</span>" % OK
    tip = ", ".join("%s (%d)" % kv for kv in sorted(tally.items(), key=lambda kv: (-kv[1], kv[0])))
    return "<span style='color:%s' title='%s'>%d of %d</span>" % (GREY, _e(tip), n, b.get("sessions", 0))


def render_board(entries, theme="dark"):
    """Leaderboard index over machines: entries are (folder, board.json dict), each linking to its own index."""
    CSS, theme_css = _base_css(theme)
    head = ("machine", "store", "sessions", "goals", "completed", "successful", "did not complete", "retries",
            "hottest peak C", "sessions with notes")
    rows = [("<a href='%s/index.html'>%s</a>" % (_e(f), _e(", ".join(b.get("machines") or [f]))), _e(b.get("header", "")),
             b.get("sessions", 0), b.get("goals", 0), b.get("completed", 0), b.get("correct", 0), b.get("failed_midway", 0),
             b.get("retries", 0), _n(b.get("peak_c")),
             _board_checks_cell(b))
            for f, b in entries]
    body = ("<h1>Thermal leaderboard</h1><p style='opacity:.7;font-size:12px'>%d machines · one row per machine; open a "
            "machine for its sessions, and a session for its laws and charts</p><div class='th-box'>%s</div>" % (
                len(rows), _table(head, rows)))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Thermal leaderboard</title><style>%s%s%s</style>"
            "</head><body>%s</body></html>" % (CSS, EXTRA_CSS, theme_css, body))
