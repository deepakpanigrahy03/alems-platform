"""
core/validation/thermal_platforms.py: the platform of each run and the levels its platform profile sets.

Platform profiles are heatguard's (gb10, mac, x86-intel, and any later one), found the way heatguard finds them:
installed packages registering the entry point group "heatguard.platforms", plus heatguard's own generic.json. The
profile JSON is read from the package's file list (importlib.metadata); no heatguard code is imported or run.
Identification follows heatguard's identify(): first a GPU name, DMI product or device tree model listed in the
profile's identity, then the first profile whose "requires" (os, arch, hwmon devices) all match. The facts come from
the run's hardware_config row, not from the machine running the command, so a store is judged by the hardware that
recorded it. hardware_config does not store hwmon device names; they are inferred from the CPU vendor (GenuineIntel:
coretemp, AuthenticAMD: k10temp) and the inference is reported. A run that matches no profile is "generic": its
level laws are not checked, never judged against another platform's numbers.
"""
import json
import os

GROUP = "heatguard.platforms"
LAW_LEVEL = {"peak_below_stop": ("stop_c", 1), "start_temperature": ("start_cap_c", 1), "gpu_clock_floor": ("clock_throttle_mhz", 0)}


def _json_files(dist):
    out = []
    for f in dist.files or []:
        if str(f).endswith(".json"):
            p = str(dist.locate_file(f))
            if os.path.exists(p):
                out.append(p)
    return out


def _load(path):
    try:
        with open(path) as fh:
            p = json.load(fh)
    except (OSError, ValueError):
        return None
    if not all(k in p for k in ("platform", "identity", "values")):
        return None
    p["_path"] = path
    return p


def profiles():
    """{platform name: profile dict with _path and _package} of every installed heatguard platform profile."""
    try:
        from importlib.metadata import distribution, entry_points, PackageNotFoundError
    except ImportError:
        return {}
    found = {}
    eps = entry_points()
    group = eps.select(group=GROUP) if hasattr(eps, "select") else eps.get(GROUP, [])
    for ep in group:
        dist = getattr(ep, "dist", None)
        if dist is None:
            continue
        for path in _json_files(dist):
            p = _load(path)
            if p and p["platform"] == ep.name:
                p["_package"] = "%s %s" % (dist.metadata["Name"], dist.version)
                found[p["platform"]] = p
    try:
        hg = distribution("heatguard")
        for path in _json_files(hg):
            if os.path.basename(path) == "generic.json":
                p = _load(path)
                if p:
                    p["_package"] = "heatguard %s" % hg.version
                    found.setdefault("generic", p)
    except PackageNotFoundError:
        pass
    return found


def facts(row):
    """heatguard identification facts from one hardware_config row (dict); inferences listed under _inferred."""
    arch = (row.get("cpu_architecture") or "").lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(arch, arch)
    kernel = (row.get("kernel_version") or "").lower()
    maker = (row.get("system_manufacturer") or "").lower()
    os_name = "darwin" if ("darwin" in kernel or maker.startswith("apple")) else "linux"
    vendor = (row.get("cpu_vendor") or "").lower()
    model = (row.get("cpu_model") or "").lower()
    if not vendor:                   # some stores leave cpu_vendor empty: take the vendor from the CPU model text
        vendor = "genuineintel" if "intel" in model else ("authenticamd" if "amd" in model else "")
    hw = {"genuineintel": ["coretemp"], "authenticamd": ["k10temp"]}.get(vendor, [])
    return {"gpu_name": row.get("gpu_model"), "dmi_product": row.get("system_product"), "device_tree_model": None,
            "os": os_name, "arch": arch, "hwmon_devices": hw,
            "_inferred": ["os from kernel or manufacturer"] + (["hwmon %s from %s" % (hw[0], "cpu_vendor" if row.get("cpu_vendor") else "cpu_model")] if hw else [])}


def identify(profs, f):
    """heatguard's rule: identity lists first, then requires; None when nothing matches."""
    keys = (("gpu_names", "gpu_name"), ("dmi_product_names", "dmi_product"), ("device_tree_models", "device_tree_model"))
    for name, p in sorted(profs.items()):
        for lk, fk in keys:
            if f.get(fk) and f[fk] in (p["identity"].get(lk) or []):
                return name, "identity %s" % lk
    for name, p in sorted(profs.items()):
        req = p["identity"].get("requires")
        if not req:
            continue
        ok = all((bool(set(v) & set(f.get(k) or [])) if k == "hwmon_devices" else f.get(k) in v) for k, v in req.items())
        if ok:
            return name, "requires %s" % ",".join(sorted(req))
    return None, "no profile matches"


def label(p, row):
    """Public machine name: GB10 (GN100), MAC (Mac16,10), X86-INTEL (cpu model)."""
    product = (row.get("system_product") or "").split()
    tail = product[-1] if product else (row.get("cpu_model") or "")
    return "%s (%s)" % (p["platform"].upper(), tail) if tail else p["platform"].upper()


def value(p, key):
    v = (p or {}).get("values", {}).get(key)
    return v.get("value") if isinstance(v, dict) else v


def runs_platform(conn, run_ids):
    """{run: {name, label, profile, how, source, inferred}}; one lookup per hardware row."""
    if not run_ids:
        return {}
    cols = [r[1] for r in conn.execute("PRAGMA table_info(hardware_config)")]
    if not cols:
        return {}
    hw = dict(conn.execute("SELECT run_id, hw_id FROM runs WHERE run_id IN (%s)" % ",".join("?" * len(run_ids)), run_ids))
    profs = profiles()
    cache, out = {}, {}
    for run in run_ids:
        h = hw.get(run)
        if h not in cache:
            r = conn.execute("SELECT * FROM hardware_config WHERE hw_id = ?", (h,)).fetchone()
            row = dict(zip(cols, r)) if r else {}
            f = facts(row)
            name, how = identify({k: v for k, v in profs.items() if k != "generic"}, f)
            p = profs.get(name) if name else profs.get("generic")
            cache[h] = {"name": name or "generic", "profile": p, "how": how, "row": row, "inferred": f["_inferred"],
                        "label": label(p, row) if p and name else "generic",
                        "source": "%s %s (%s)" % (p.get("_package", ""), os.path.basename(p["_path"]),
                                                  p.get("validation_status", "")) if p else "no heatguard profiles installed"}
        out[run] = cache[h]
    return out


def apply_levels(results, plat, hold, fail, unchecked):
    """Judge the level laws per run against that run's own platform profile; no value means not checked."""
    for i, (law, rows, err) in enumerate(results):
        spec = LAW_LEVEL.get(law["id"])
        if spec is None or not rows:
            continue
        key, side = spec
        new = []
        for k, l, r, st, d in rows:
            if st == "excluded":
                new.append((k, l, r, st, d))
                continue
            lv = value((plat.get(k) or {}).get("profile"), key)
            if lv is None:
                new.append((k, l, None, unchecked, None) if side == 1 else (k, None, r, unchecked, None))
                continue
            if side == 1:
                r = float(lv)
            else:
                l = float(lv)
            if l is None or r is None:
                new.append((k, l, r, unchecked, None))
                continue
            d = float(l) - float(r)
            new.append((k, l, r, hold if d <= law.get("tolerance", 0) else fail, d))
        results[i] = (law, new, err)


def zone_labels(p, store_zones):
    """{store zone id: label}; profile zones are numbered from 0, the store's from 1 when it has no zone 0."""
    zl = ((p or {}).get("chip_sensors") or {}).get("zone_labels") or {}
    if not zl:
        return {}
    off = 1 if store_zones and min(store_zones) == 1 and "0" in zl else 0
    return {str(z): zl.get(str(z - off), "") for z in store_zones}
