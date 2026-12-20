"""
core/cli/show_thermal_page.py: writes the HTML page of `alems show thermal --html [PATH] [--theme dark|white]`.

Gathers what show_thermal already computed (trust law rows, HeatSpan Account, heatguard marks) into the page data and
renders it with core/validation/thermal_show_html.py. Default path: the store's artifacts folder,
thermal_session_<id>.html, the same place `show energy` writes its pages.
"""
import os


def _runs(ids, results, rw, hg, plat=None):
    from core.validation import heatguard_files as hgf
    laws = {law["id"]: {k: (l, r) for k, l, r, _, _ in rows or []} for law, rows, _ in results}
    g = lambda law, run, side: (laws.get(law, {}).get(run) or (None, None))[side]
    out = []
    for run in ids:
        wid, w = hgf.watchdog_at(hg, rw.get(run, (0,))[0] or 0) if hg and hg.get("read") else (None, None)
        stop = g("peak_below_stop", run, 1)
        p = (plat or {}).get(run) or {}
        out.append({"run": run, "start": g("start_temperature", run, 0), "peak": g("peak_below_stop", run, 0),
                    "stop": None if stop is None else float(stop), "throttle_ns": g("no_gpu_throttle", run, 0),
                    "clock": g("gpu_clock_floor", run, 1), "margin": g("gpu_temperature_margin", run, 1),
                    "levels": "watchdog %s" % wid if w and w.get("levels") else "%s profile" % p.get("name", "no")})
    return out


def _first(plat, key):
    from core.validation import thermal_platforms as tp
    for p in (plat or {}).values():
        v = tp.value(p.get("profile"), key)
        if v is not None:
            return v
    return None


def write_page(a, store, catalog, sid, acc, info, ids, results, rw, hg, tl, plat=None, public=None):
    """Write the page; returns its path."""
    from core.validation import thermal_show_html as page
    lv = tl.levels(catalog)
    marks = []
    if hg and hg.get("read") and info.get("start_ns"):
        from core.validation import heatguard_files as hgf
        marks = [((m[0] - info["start_ns"]) / 1e9, m[1], m[3]) for m in hgf.marks_between(hg, info["start_ns"], info["end_ns"])]
    from core.validation import thermal_platforms as tp
    runs = _runs(ids, results, rw, hg, plat)
    stops = [r["stop"] for r in runs if r["stop"] is not None]
    d = {"session": sid, "store": os.path.basename(os.path.dirname(os.path.abspath(str(store)))) or "store", "catalog": catalog.get("version"), "acc": acc, "info": info, "tl": tl,
         "results": results, "runs": runs, "marks": marks,
         "levels": {"stop_c": min(stops) if stops else None, "start_c": _first(plat, "start_cap_c")},
         "header": public, "platforms": sorted({"%s: platform profile, matched by %s" % (p["label"], p["how"])
                                                for p in (plat or {}).values()}),
         "baseline_c": info.get("baseline_c"), "trace_t": info.get("trace_t", []), "trace_y": info.get("trace_y", []),
         "duration_s": info.get("duration_s", 0), "windows": info.get("windows", []), "samples": info.get("samples", []),
         "start_ns": info.get("start_ns"), "goal_links": getattr(a, "goal_links", False),
         "zone_labels": tp.zone_labels(next(iter((plat or {}).values()), {}).get("profile"), info.get("zones", [])),
         "extra_notes": ["levels per run from its platform profile, or from the external watchdog's files when given; "
                         "zone labels from the profile"]}
    out = a.html or os.path.join(os.path.dirname(str(store)), "artifacts", "thermal_session_%s.html" % sid)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page.render(d, a.theme))
    return out
