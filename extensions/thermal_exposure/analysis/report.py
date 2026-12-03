"""One-page Markdown summary of a calibration run for gate G3 (steps in order: measurement validity,
prediction validity, explanation of departures, research value)."""
import numpy as np


def _f(x, fmt="%.3g"):
    return "n/a" if x is None or (isinstance(x, float) and not np.isfinite(x)) else fmt % x


def g3_summary(con_out, run_id, cfg):
    steps = con_out.execute("SELECT session_id, level, cycle, hold_s, step_power_w, power_spread_rel, token_check, "
                            "steady_power, settled, settled_at_s, coverage, fit_input, main_change, reasons "
                            "FROM te_calibration_step WHERE analysis_run_id=? ORDER BY level, cycle",
                            (run_id,)).fetchall()
    fits = con_out.execute("SELECT sensor_name, fit_input, model_terms, n_steps, r_c_per_w, r_lo, r_hi, tau1_s, "
                           "tau1_lo, tau1_hi, tau2_s, final_rise_c, excitation_check, fit_rmse_c, heldout_rmse_rel, "
                           "heldout_integral_rel, residual_lag1_acf, model_case, note FROM te_calibration "
                           "WHERE analysis_run_id=? AND scope='all' ORDER BY sensor_name, fit_input, model_terms",
                           (run_id,)).fetchall()
    groups = con_out.execute("SELECT sensor_name, scope, r_c_per_w, tau1_s FROM te_calibration WHERE analysis_run_id=? "
                             "AND (scope LIKE 'level=%' OR scope LIKE 'cycle=%') ORDER BY sensor_name, scope",
                             (run_id,)).fetchall()
    outs = con_out.execute("SELECT name, subject, value, unit, evidence FROM te_calibration_output "
                           "WHERE analysis_run_id=? ORDER BY name, subject", (run_id,)).fetchall()
    used = [s for s in steps if s[11] != "excluded"]
    case = fits[0][17] if fits else "association_only"
    L = ["# Gate G3 summary: thermal response calibration", "",
         "Machine profile `%s`, channel `%s`, settling sensor `%s`, analysis run %s." % (
             cfg["machine_profile"], cfg["channel"], cfg["settling_sensor"], run_id), "",
         "## 1. Measurement validity", "",
         "%d holds found, %d qualified (%d constant step, %d power trace). Model case: **%s**; superposition: "
         "**not tested** (no combined-load sessions), so the several-inputs case cannot be claimed." % (
             len(steps), len(used), sum(1 for s in used if s[11] == "constant_step"),
             sum(1 for s in used if s[11] == "power_trace"), case), "",
         "| Level | Cycle | Hold s | dP W | Spread | Tokens | Steady | Settled (s) | Coverage | Fit input | Reasons |",
         "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for s in steps:
        L.append("| %s | %s | %.0f | %s | %s | %s | %s | %s (%s) | %s | %s | %s |" % (
            _f(s[1], "%g"), s[2], s[3], _f(s[4], "%.1f"), _f(s[5], "%.3f"), s[6], s[7], s[8], _f(s[9], "%.0f"),
            _f(s[10], "%.3f"), s[11], s[13] or ""))
    L += ["", "## 2. Prediction validity (held-out cycle)", "",
          "| Sensor | Input | Terms | n | R C/W [95 %] | tau1 s [95 %] | tau2 s | Final rise C | Excitation | "
          "RMSE C | Held-out RMSE / peak | Held-out integral | Lag-1 ACF | Note |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for f in fits:
        if f[1] == "cooling":
            continue
        L.append("| %s | %s | %d | %d | %s [%s, %s] | %s [%s, %s] | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            f[0], f[1], f[2], f[3], _f(f[4], "%.4f"), _f(f[5], "%.4f"), _f(f[6], "%.4f"), _f(f[7], "%.0f"),
            _f(f[8], "%.0f"), _f(f[9], "%.0f"), _f(f[10], "%.0f"), _f(f[11], "%.1f"), f[12] or "", _f(f[13]),
            _f(f[14]), _f(f[15]), _f(f[16], "%.2f"), f[18] or ""))
    L += ["", "## 3. Departures: linearity across levels and repeatability across cycles", "",
          "| Sensor | Group | R C/W | tau s |", "| --- | --- | --- | --- |"]
    for g in groups:
        L.append("| %s | %s | %s | %s |" % (g[0], g[1], _f(g[2], "%.4f"), _f(g[3], "%.0f")))
    L += ["", "Tolerances (provisional, from the config): linearity %s, repeatability %s of the mean R and tau." % (
        cfg["rules"]["linearity_max_rel"], cfg["rules"]["repeatability_max_rel"]), "",
          "## 4. Outputs for later sessions", "", "| Name | Subject | Value | Unit | Evidence |",
          "| --- | --- | --- | --- | --- |"]
    for o in outs:
        L.append("| %s | %s | %s | %s | %s |" % (o[0], o[1], _f(o[2], "%.4g"), o[3] or "", o[4]))
    L += ["", "## Research value", "",
          "To be judged by the authors from sections 1 to 3: is the effect larger than session-to-session noise, "
          "and is the response linear across levels? CPU and combined steps were not run: those channels are "
          "not calibrated."]
    return "\n".join(L) + "\n"
