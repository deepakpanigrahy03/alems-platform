"""
Thermal response calibration from load-step sessions (calibration_steps plan).

For every calibration_step label:
  qualify   token check (completion_tokens = n x max_tokens), steady power, settled,
            coverage, and whether the named channel was the main power change
  fit       R and tau per sensor, one and two terms, from qualified holds:
              constant step   steady power
              power trace     settled but power not steady (measured power as input)
              cooling         the tail after each hold (tau only)
  check     linearity across load levels, repeatability across cycles,
            held-out error (fit on the other cycles, predict this one)
  outputs   tau per sensor, idle length, idle drift tolerance and cooling threshold
            from noise, observed value-change interval and step per sensor

All limits come from the analysis config; nothing machine-specific is in the code.
Superposition needs combined-load sessions; without them it is reported as not tested.
"""
import json
import logging
import time

import numpy as np

from . import fit as F
from . import series as S
from . import store as ST

log = logging.getLogger(__name__)

METHOD_QUALIFY = "thermal_step_qualify_v1"
METHOD_FIT = "thermal_step_fit_v1"
METHOD_OUTPUT = "thermal_calibration_outputs_v1"


def _progress(msg, *args):
    log.info("[%s] " + msg, time.strftime("%H:%M:%S"), *args)


def bin_mean(t_s, y, valid, width=1.0):
    """Mean of valid samples per bin of `width` seconds; returns (bin centre times, means)."""
    t_s, y = t_s[valid], y[valid]
    if len(t_s) == 0:
        return np.array([]), np.array([])
    b = np.floor(t_s / width).astype(np.int64)
    uniq, inv = np.unique(b, return_inverse=True)
    sums = np.bincount(inv, weights=y)
    cnt = np.bincount(inv)
    tm = np.bincount(inv, weights=t_s) / cnt
    return tm, sums / cnt


def _mean_in(series, start_ns, end_ns, scale=1.0):
    w = series.window(start_ns, end_ns)
    v = w.value[w.valid]
    return float(np.mean(v)) * scale if len(v) else np.nan


def settle_time(t_s, temp, window_s, max_slope_c_per_min, hold_s):
    """First time the trailing-window slope stays below the limit for hold_s; None if never."""
    if len(t_s) < 3:
        return None
    slope = F.sliding_slope(t_s, temp, window_s) * 60.0
    ok = np.abs(slope) < max_slope_c_per_min
    start = None
    for i in range(len(t_s)):
        if ok[i]:
            if start is None:
                start = t_s[i]
            if t_s[i] - start >= hold_s:
                return float(start)
        else:
            start = None
    return None


def observed_change(series):
    """Median interval between value changes and smallest non-zero step, from valid samples (evidence only)."""
    v, t = series.value[series.valid], series.t_ns[series.valid]
    if len(v) < 3:
        return np.nan, np.nan
    d = np.diff(v)
    ch = np.nonzero(d != 0)[0]
    if len(ch) < 2:
        return np.nan, np.nan
    interval = float(np.median(np.diff(t[ch + 1])) / 1e6)
    step = float(np.min(np.abs(d[ch])))
    return interval, step


def superposition_check(t_s, measured_rise, predicted_rise, rms_max_rel=0.10, integral_max_rel=0.05):
    """Combined-load check: predicted rise (sum of single-channel responses) against measured.

    Pass when RMS error < rms_max_rel x peak measured rise and integral error < integral_max_rel.
    Returns (passed, rms_rel, integral_rel).
    """
    m = np.asarray(measured_rise, dtype=float)
    p = np.asarray(predicted_rise, dtype=float)
    peak = np.max(np.abs(m))
    rms_rel = float(np.sqrt(np.mean((p - m) ** 2)) / peak) if peak > 0 else np.inf
    trap = np.trapezoid if hasattr(np, "trapezoid") else np.trapz
    mi, pi = trap(m, t_s), trap(p, t_s)
    int_rel = float(abs(pi - mi) / abs(mi)) if mi else np.inf
    return (rms_rel < rms_max_rel and int_rel < integral_max_rel), rms_rel, int_rel


def two_terms_valid(params, longest_hold_s, min_share=0.05, min_ratio=2.0, max_tau_factor=5.0):
    """A two-term fit counts only if both terms carry a real share of R, the time constants differ by at least
    min_ratio, and the slow one is not far beyond what the hold can show."""
    r1, t1, r2, t2 = params
    total = r1 + r2
    return (total > 0 and min(r1, r2) / total >= min_share and t2 / t1 >= min_ratio
            and t2 <= max_tau_factor * longest_hold_s)


class Step:
    """One held load level and its qualification."""

    def __init__(self, **kw):
        self.__dict__.update(kw)
        self.reasons = []


def qualify_steps(con, sessions, cfg, profile):
    """Find and qualify every calibration step in the given sessions."""
    rules = cfg["rules"]
    channel = cfg["channel"]
    ch_key = S.resolve_key(con, channel, profile)
    comp_keys = {c: S.resolve_key(con, c, profile) for c in cfg["component_channels"]}
    settle_key = S.resolve_key(con, cfg["settling_sensor"], profile)
    exp_tokens = {float(k): int(v) for k, v in cfg["expected_completion_tokens"].items()}
    steps = []
    for sid in sessions:
        w = S.session_window(con, sid)
        end = w["end_ns"] or 2 ** 62
        labels = S.spans(con, "calibration_step", w["start_ns"], end)
        if not labels:
            _progress("session %s: no calibration_step label, skipped", sid)
            continue
        power = S.load(con, sid, ch_key)
        comps = {c: S.load(con, sid, k) for c, k in comp_keys.items()}
        settle = S.load(con, sid, settle_key)
        runs = S.runs_in_window(con, w["start_ns"], end)
        for lab in labels:
            a = S.span_attributes(con, lab["span_id"])
            s0, s1 = lab["start_ns"], lab["end_ns"]
            if s1 is None:
                _progress("session %s: step %s still open, skipped", sid, lab["name"])
                continue
            level = a.get("level")
            best = max(runs, key=lambda r: min(r["end_ns"], s1) - max(r["start_ns"], s0), default=None)
            st = Step(session_id=sid, span_id=lab["span_id"], run_id=best["run_id"] if best else None,
                      channel=channel, level=level, hold_start_ns=s0, hold_end_ns=s1,
                      hold_s=(s1 - s0) / 1e9, session_end_ns=w["end_ns"])
            base0 = s0 - int(rules["baseline_s"] * 1e9)
            st.baseline_power_w = _mean_in(power, base0, s0, 1e-3)
            late0 = s0 + int((1 - rules["steady_power"]["window_fraction"]) * (s1 - s0))
            pw = power.window(late0, s1)
            pv = pw.value[pw.valid] / 1e3
            st.step_power_w = float(np.median(pv)) - st.baseline_power_w if len(pv) else np.nan
            if len(pv) and np.isfinite(st.step_power_w) and st.step_power_w > 0:
                lo, hi = np.percentile(pv, rules["steady_power"]["spread_percentiles"])
                st.power_spread_rel = float((hi - lo) / st.step_power_w)
                st.steady_power = "pass" if st.power_spread_rel <= rules["steady_power"]["max_rel"] else "fail"
            else:
                st.power_spread_rel, st.steady_power = np.nan, "unknown"
                st.reasons.append("no power step")
            # token check: completion_tokens = n x max_tokens (finish_reason is not usable, see KNOWN_BUGS)
            st.completion_tokens = best["completion_tokens"] if best else None
            st.expected_tokens = exp_tokens.get(float(level)) if level is not None else None
            if st.completion_tokens is None or st.expected_tokens is None:
                st.token_check = "unknown"
                st.reasons.append("token count or expected count missing")
            else:
                st.token_check = "pass" if int(st.completion_tokens) == st.expected_tokens else "fail"
                if st.token_check == "fail":
                    st.reasons.append("completion_tokens %s != %s" % (st.completion_tokens, st.expected_tokens))
            sw = settle.window(s0, s1)
            ts = sw.t_s(s0)[sw.valid]
            tv = sw.value[sw.valid]
            bt, bv = bin_mean(ts, tv, np.ones(len(ts), dtype=bool), 1.0)
            sr = rules["settled"]
            st.settled_at_s = settle_time(bt, bv, sr["window_s"], sr["max_slope_c_per_min"], sr["hold_s"])
            st.settled = "pass" if st.settled_at_s is not None else ("fail" if len(bt) else "unknown")
            if st.settled != "pass":
                st.reasons.append("not settled")
            mi = cfg["max_interval_s"]
            st.coverage = min(power.coverage(s0, s1, mi["power"]), settle.coverage(s0, s1, mi["temperature"]))
            st.coverage_check = "pass" if st.coverage >= rules["coverage_min"] else "fail"
            if st.coverage_check == "fail":
                st.reasons.append("coverage %.3f" % st.coverage)
            dps = {}
            for c, ser in comps.items():
                b = _mean_in(ser, base0, s0, 1e-3)
                lw = ser.window(late0, s1)
                lv = lw.value[lw.valid] / 1e3
                dps[c] = abs(float(np.median(lv)) - b) if len(lv) and np.isfinite(b) else np.nan
            total = np.nansum(list(dps.values()))
            share = dps.get(channel, np.nan) / total if total > 0 else np.nan
            st.channel_deltas_w = dps
            st.main_change = "unknown" if not np.isfinite(share) else (
                "pass" if share >= rules["main_change_min_share"] else "fail")
            if st.main_change != "pass":
                st.reasons.append("named channel not the main change (share %s)" % (
                    "%.2f" % share if np.isfinite(share) else "unknown"))
            st.cooling_s = ((w["end_ns"] - s1) / 1e9) if w["end_ns"] else None
            # A constant step must settle; a power-trace fit uses the measured power and does not need it
            # (drifting power keeps the temperature moving by definition).
            if st.token_check != "pass" or st.coverage_check != "pass" or st.main_change != "pass":
                st.fit_input = "excluded"
            elif st.steady_power == "pass":
                st.fit_input = "constant_step" if st.settled == "pass" else "excluded"
            else:
                st.fit_input = "power_trace"
            steps.append(st)
            _progress("step session=%s level=%s hold=%.0f s dP=%.1f W spread=%.3f tokens=%s settled=%s cov=%.3f -> %s",
                      sid, level, st.hold_s, st.step_power_w, st.power_spread_rel, st.token_check,
                      st.settled, st.coverage, st.fit_input)
    # cycle = order of the step among steps of the same level
    for lvl in sorted({s.level for s in steps}, key=lambda x: (x is None, x)):
        for i, s in enumerate(sorted([s for s in steps if s.level == lvl], key=lambda s: s.hold_start_ns)):
            s.cycle = i + 1
    return steps


def hold_data(con, step, key, power_key, kind, bin_s):
    """Binned (t_s, rise_c, dp) for one step and sensor; dp is a constant or a power grid."""
    ser = S.load(con, step.session_id, key)
    base = _mean_in(ser, step.hold_start_ns - int(60e9), step.hold_start_ns)
    w = ser.window(step.hold_start_ns, step.hold_end_ns)
    t, y = bin_mean(w.t_s(step.hold_start_ns), w.value, w.valid, bin_s)
    if not np.isfinite(base) or len(t) < 10:
        return None
    rise = y - base
    if kind == "constant_step":
        return t, rise, step.step_power_w
    p = S.load(con, step.session_id, power_key).window(step.hold_start_ns, step.hold_end_ns)
    grid = F.average_power_on_grid(t, p.t_s(step.hold_start_ns)[p.valid], p.value[p.valid] / 1e3)
    return t, rise, grid - step.baseline_power_w


def cooling_data(con, step, key, bin_s):
    if not step.session_end_ns:
        return None
    ser = S.load(con, step.session_id, key).window(step.hold_end_ns, step.session_end_ns)
    t, y = bin_mean(ser.t_s(step.hold_end_ns), ser.value, ser.valid, bin_s)
    return (t, y) if len(t) >= 30 else None


def _predict(h, params, terms, kind):
    return F.predict_step(h[0], h[2], params, terms) if kind == "constant_step" else \
        F.predict_trace(h[0], h[2], params, terms)


def _fit(holds, terms, kind, tau_guess):
    return F.fit_steps(holds, terms, tau_guess) if kind == "constant_step" else F.fit_traces(holds, terms, tau_guess)


def heldout(data, terms, kind, tau_guess):
    """Fit on the other cycles, predict each cycle in turn; mean relative RMSE and integral error."""
    cycles = sorted({c for c, _ in data})
    rel, integ = [], []
    for c in cycles:
        train = [h for cc, h in data if cc != c]
        test = [h for cc, h in data if cc == c]
        if not train or not test:
            continue
        res = _fit(train, terms, kind, tau_guess)
        for h in test:
            pred = _predict(h, res.params, terms, kind)
            peak = np.max(np.abs(h[1]))
            if peak <= 0:
                continue
            rel.append(float(np.sqrt(np.mean((pred - h[1]) ** 2)) / peak))
            mi = np.trapezoid(h[1], h[0]) if hasattr(np, "trapezoid") else np.trapz(h[1], h[0])
            pi = np.trapezoid(pred, h[0]) if hasattr(np, "trapezoid") else np.trapz(pred, h[0])
            integ.append(float(abs(pi - mi) / abs(mi)) if mi else np.nan)
    if not rel:
        return np.nan, np.nan
    return float(np.mean(rel)), float(np.nanmean(integ))


def calibrate(con_src, con_out, run_id, sessions, cfg, profile):
    """Qualify steps, fit every sensor, write te_calibration_step, te_calibration, te_calibration_output."""
    rules = cfg["rules"]
    mp = cfg["machine_profile"]
    for mid, desc, params in (
            (METHOD_QUALIFY, "Calibration hold qualification: tokens, steady power, settled, coverage, main change",
             rules),
            (METHOD_FIT, "Step response fit (one and two terms; constant step or measured power trace; cooling)",
             {"bin_s": cfg["bin_s"], "baseline_s": rules["baseline_s"], "tau_guess_s": cfg["tau_guess_s"],
              "ci": "95 % from log-scale covariance", "two_term_rule": "kept only if held-out RMSE is lower"}),
            (METHOD_OUTPUT, "Outputs for later sessions from calibration fits and idle noise",
             {"idle_length": "3 x slowest tau", "noise": "1.4826 x MAD of pre-idle windows", "k": rules["noise_k"]})):
        ST.register_method(con_out, mid, "1", desc, params)

    steps = qualify_steps(con_src, sessions, cfg, profile)
    for s in steps:
        ST.insert(con_out, "te_calibration_step", dict(
            analysis_run_id=run_id, session_id=s.session_id, span_id=s.span_id, run_id=s.run_id,
            channel_name=s.channel, level=s.level, cycle=s.cycle, hold_start_ns=s.hold_start_ns,
            hold_end_ns=s.hold_end_ns, hold_s=s.hold_s, baseline_power_w=_nn(s.baseline_power_w),
            step_power_w=_nn(s.step_power_w), power_spread_rel=_nn(s.power_spread_rel),
            completion_tokens=s.completion_tokens, expected_tokens=s.expected_tokens, token_check=s.token_check,
            steady_power=s.steady_power, settled=s.settled, settled_at_s=s.settled_at_s, coverage=_nn(s.coverage),
            coverage_check=s.coverage_check, fit_input=s.fit_input, main_change=s.main_change,
            cooling_s=s.cooling_s, reasons="; ".join(s.reasons) or None, method_id=METHOD_QUALIFY))
    con_out.commit()

    power_key = S.resolve_key(con_src, cfg["channel"], profile)
    main_ok = [s for s in steps if s.main_change == "pass" and s.fit_input != "excluded"]
    model_case = "single_input_candidate" if len(main_ok) >= rules["min_steps_per_channel"] else "association_only"
    summary = {"steps": steps, "model_case": model_case, "sensors": {}}
    for sensor in cfg["fit_sensors"]:
        key = S.resolve_key(con_src, sensor, profile)
        res_c = cfg["resolution_c"].get(sensor, cfg["resolution_c"]["default"])
        sens = summary["sensors"][sensor] = {"resolution_c": res_c}
        for kind in ("constant_step", "power_trace"):
            data = []
            for s in steps:
                if s.fit_input != kind:
                    continue
                h = hold_data(con_src, s, key, power_key, kind, cfg["bin_s"])
                if h is not None:
                    data.append((s.cycle, h, s))
            if not data:
                continue
            holds = [(c, h) for c, h, _ in data]
            choice = {}
            for terms in (1, 2):
                try:
                    res = _fit([h for _, h in holds], terms, kind, cfg["tau_guess_s"])
                except Exception as e:                         # a failed two-term fit is reported, not fatal
                    log.warning("fit %s %s %d terms failed: %s", sensor, kind, terms, e)
                    continue
                ho_rel, ho_int = heldout(holds, terms, kind, cfg["tau_guess_s"])
                choice[terms] = (res, ho_rel, ho_int)
            if not choice:
                continue
            best = 1
            longest = max(h[0][-1] for _, h in holds)
            if 2 in choice and not two_terms_valid(choice[2][0].params, longest):
                choice[2] = (choice[2][0], np.nan, np.nan)            # degenerate: one term vanished or ran away
            if 2 in choice and np.isfinite(choice[2][1]) and np.isfinite(choice[1][1]) and choice[2][1] < choice[1][1]:
                best = 2
            for terms, (res, ho_rel, ho_int) in choice.items():
                p = res.params
                r_total = p[0] if terms == 1 else p[0] + p[2]
                mean_dp = float(np.mean([s.step_power_w for _, _, s in data]))
                final_rise = r_total * mean_dp
                tt = np.concatenate([h[0] for _, h in holds])
                acf, trend = F.residual_diagnostics(tt, res.residuals)
                ST.insert(con_out, "te_calibration", dict(
                    analysis_run_id=run_id, machine_profile=mp, sensor_name=sensor, channel_name=cfg["channel"],
                    fit_input=kind, scope="all", model_terms=terms, n_steps=len(holds),
                    r_c_per_w=float(r_total), r_lo=float(res.lo[0]) if terms == 1 else None,
                    r_hi=float(res.hi[0]) if terms == 1 else None, tau1_s=float(p[1]), tau1_lo=float(res.lo[1]),
                    tau1_hi=float(res.hi[1]), r2_c_per_w=float(p[2]) if terms == 2 else None,
                    tau2_s=float(p[3]) if terms == 2 else None, final_rise_c=float(final_rise),
                    excitation_check="pass" if final_rise >= rules["excitation_factor"] * res_c else "fail",
                    fit_rmse_c=res.rmse, heldout_rmse_rel=_nn(ho_rel), heldout_integral_rel=_nn(ho_int),
                    residual_lag1_acf=_nn(acf), residual_trend_c_per_min=_nn(trend), model_case=model_case,
                    superposition="not_tested", method_id=METHOD_FIT,
                    note=("selected" if terms == best else ("not selected" if terms == 1 or np.isfinite(ho_rel)
                                                             else "not selected (degenerate two-term fit)")) +
                         ("; terms 2 has R1 in r_c_per_w total, R1 = %.5g" % p[0] if terms == 2 else "")))
            sens[kind] = {"best_terms": best, "fits": {t: (c[0].params.tolist(), c[1], c[2]) for t, c in choice.items()},
                          "n": len(holds)}
            if kind == "constant_step":
                sens["linearity"] = _per_group(con_out, run_id, mp, sensor, cfg, data, "level", rules)
                sens["repeatability"] = _per_group(con_out, run_id, mp, sensor, cfg, data, "cycle", rules)
        taus = []
        for s in steps:
            if s.fit_input == "excluded":
                continue
            cd = cooling_data(con_src, s, key, cfg["bin_s"])
            if cd is None:
                continue
            try:
                res = F.fit_cooling(cd[0], cd[1], cfg["tau_guess_s"])
            except Exception as e:
                log.warning("cooling fit %s failed: %s", sensor, e)
                continue
            taus.append(res.params[1])
            ST.insert(con_out, "te_calibration", dict(
                analysis_run_id=run_id, machine_profile=mp, sensor_name=sensor, channel_name=cfg["channel"],
                fit_input="cooling", scope="session=%s;level=%s;cycle=%s" % (s.session_id, s.level, s.cycle),
                model_terms=1, n_steps=1, tau1_s=float(res.params[1]), tau1_lo=float(res.lo[1]),
                tau1_hi=float(res.hi[1]), fit_rmse_c=res.rmse, model_case=model_case, superposition="not_tested",
                method_id=METHOD_FIT, note="tail %.0f s; amplitude %.2f C" % (cd[0][-1], res.params[0])))
        sens["cooling_tau_s"] = taus
        _progress("sensor %s fitted", sensor)
    con_out.commit()
    _outputs(con_src, con_out, run_id, sessions, cfg, profile, summary)
    con_out.commit()
    return summary


def _per_group(con_out, run_id, mp, sensor, cfg, data, attr, rules):
    """One-term constant-step fit per level (linearity) or per cycle (repeatability); relative spread of R and tau."""
    groups = {}
    for c, h, s in data:
        groups.setdefault(getattr(s, attr), []).append(h)
    rs, taus = [], []
    for g, holds in sorted(groups.items(), key=lambda kv: (kv[0] is None, kv[0])):
        res = F.fit_steps(holds, 1, cfg["tau_guess_s"])
        rs.append(res.params[0])
        taus.append(res.params[1])
        ST.insert(con_out, "te_calibration", dict(
            analysis_run_id=run_id, machine_profile=mp, sensor_name=sensor, channel_name=cfg["channel"],
            fit_input="constant_step", scope="%s=%s" % (attr, g), model_terms=1, n_steps=len(holds),
            r_c_per_w=float(res.params[0]), r_lo=float(res.lo[0]), r_hi=float(res.hi[0]), tau1_s=float(res.params[1]),
            tau1_lo=float(res.lo[1]), tau1_hi=float(res.hi[1]), fit_rmse_c=res.rmse, superposition="not_tested",
            method_id=METHOD_FIT))
    if len(rs) < 2:
        return {"groups": len(rs), "r_spread_rel": None, "tau_spread_rel": None, "result": "unknown"}
    r_sp = float((max(rs) - min(rs)) / np.mean(rs))
    t_sp = float((max(taus) - min(taus)) / np.mean(taus))
    tol = rules["linearity_max_rel"] if attr == "level" else rules["repeatability_max_rel"]
    return {"groups": len(rs), "r": rs, "tau": taus, "r_spread_rel": r_sp, "tau_spread_rel": t_sp,
            "tolerance": tol, "result": "pass" if r_sp <= tol and t_sp <= tol else "fail"}


def _outputs(con_src, con_out, run_id, sessions, cfg, profile, summary):
    mp, rules = cfg["machine_profile"], cfg["rules"]

    def put(name, subject, value, unit, evidence, note=None):
        ST.insert(con_out, "te_calibration_output", dict(
            analysis_run_id=run_id, machine_profile=mp, name=name, subject=subject, value=_nn(value), unit=unit,
            evidence=evidence, note=note))

    slowest = {}
    for sensor, info in summary["sensors"].items():
        cs = info.get("constant_step") or info.get("power_trace")
        if not cs:
            continue
        p = cs["fits"][cs["best_terms"]][0]
        tau = p[1] if cs["best_terms"] == 1 else max(p[1], p[3])
        slowest[sensor] = tau
        put("tau_slowest", sensor, tau, "s", "fitted (%s terms, selected by held-out error)" % cs["best_terms"])
    main = cfg["settling_sensor"]
    if main in slowest:
        put("idle_length", main, 3 * slowest[main], "s", "3 x slowest tau of the settling sensor")
    keys = {sensor: S.resolve_key(con_src, sensor, profile) for sensor in cfg["fit_sensors"]}
    ph = ",".join("?" * len(sessions)) or "NULL"
    for sensor, key in keys.items():
        mads = [r[0] for r in con_src.execute(
            "SELECT mad_value FROM te_idle_window WHERE phase='pre' AND sensor_name=? AND session_id IN (%s)" % ph,
            [key] + list(sessions)) if r[0] is not None]
        res_c = cfg["resolution_c"].get(sensor, cfg["resolution_c"]["default"])
        if mads:
            sigma = 1.4826 * float(np.median(mads))
            put("idle_drift_tolerance", sensor, max(rules["noise_k"] * sigma, res_c), "C",
                "noise: k x 1.4826 x median MAD of %d pre-idle windows (floor: resolution)" % len(mads))
            put("cooling_threshold", sensor, max(rules["noise_k"] * sigma, res_c), "C",
                "noise: k x 1.4826 x median MAD of %d pre-idle windows (floor: resolution)" % len(mads),
                "same noise basis as drift; set separately so later evidence can change one without the other")
        intervals, steps_c = [], []
        for sid in sessions:
            iv, sc = observed_change(S.load(con_src, sid, key))
            if np.isfinite(iv):
                intervals.append(iv)
                steps_c.append(sc)
        if intervals:
            put("observed_change_interval", sensor, float(np.median(intervals)), "ms",
                "observed (median interval between value changes); not a verified hardware rate")
            put("observed_step", sensor, float(np.min(steps_c)), "C", "observed (smallest non-zero change)")
    put("recorder_overhead", cfg["channel"], None, "W", "unavailable",
        "needs idle sessions recorded at full and at low rate; none in this data")


def _nn(x):
    if x is None:
        return None
    try:
        return None if not np.isfinite(x) else float(x)
    except TypeError:
        return x
