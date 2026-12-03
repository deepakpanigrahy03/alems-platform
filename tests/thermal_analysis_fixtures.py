"""Synthetic recording store for the thermal analysis tests (only the tables the analysis reads)."""
import sqlite3

import numpy as np

DDL = """
CREATE TABLE te_session (session_id INTEGER PRIMARY KEY, start_ns INTEGER, end_ns INTEGER, workload_start_ns INTEGER,
  workload_end_ns INTEGER, pre_window_ns INTEGER, status TEXT, cooldown_status TEXT, profile_id TEXT,
  pacing_plugin TEXT, pacing_params_json TEXT, machine_profile TEXT);
CREATE TABLE spans (span_id TEXT PRIMARY KEY, run_id INTEGER, vocabulary TEXT, kind TEXT, name TEXT,
  start_ns INTEGER, end_ns INTEGER, status TEXT);
CREATE TABLE span_attributes (attr_id INTEGER PRIMARY KEY, span_id TEXT, key TEXT, value_text TEXT, value_type TEXT);
CREATE TABLE runs (run_id INTEGER PRIMARY KEY, start_time_ns INTEGER, end_time_ns INTEGER, completion_tokens INTEGER,
  workflow_type TEXT);
CREATE TABLE thermal_zones (zone_id INTEGER PRIMARY KEY, zone_type TEXT, zone_index INTEGER);
CREATE TABLE power_rails (rail_id INTEGER PRIMARY KEY, rail_name TEXT);
CREATE TABLE thermal_samples_v2 (id INTEGER PRIMARY KEY, run_id INTEGER, zone_id INTEGER, timestamp_ns INTEGER,
  temp_celsius REAL, quality_flag TEXT);
CREATE TABLE te_thermal_samples (sample_id INTEGER PRIMARY KEY, session_id INTEGER, zone_id INTEGER,
  timestamp_ns INTEGER, temp_celsius REAL, quality_flag TEXT);
CREATE TABLE power_rail_samples (rail_sample_id INTEGER PRIMARY KEY, run_id INTEGER, timestamp_ns INTEGER,
  interval_ns INTEGER, rail_id INTEGER, power_mw REAL);
CREATE TABLE te_power_rail_samples (sample_id INTEGER PRIMARY KEY, session_id INTEGER, rail_id INTEGER,
  timestamp_ns INTEGER, interval_ns INTEGER, power_mw REAL, quality_flag TEXT);
CREATE TABLE gpu_samples (sample_id INTEGER PRIMARY KEY, run_id INTEGER, gpu_index INTEGER, sample_end_ns INTEGER,
  temperature_c INTEGER);
CREATE TABLE te_gpu_temp_samples (sample_id INTEGER PRIMARY KEY, session_id INTEGER, gpu_index INTEGER,
  timestamp_ns INTEGER, temperature_c INTEGER, source TEXT, quality_flag TEXT);
CREATE TABLE te_sensor_samples (sample_id INTEGER PRIMARY KEY, session_id INTEGER, catalog_id TEXT,
  timestamp_ns INTEGER, temp_celsius REAL, quality_flag TEXT);
CREATE TABLE te_energy_samples (sample_id INTEGER PRIMARY KEY, session_id INTEGER, domain_id INTEGER,
  timestamp_ns INTEGER, energy_uj REAL, quality_flag TEXT);
CREATE TABLE te_idle_window (idle_id INTEGER PRIMARY KEY, session_id INTEGER, phase TEXT, channel_name TEXT,
  sensor_name TEXT, median_value REAL, mad_value REAL, sample_count INTEGER);
"""

PROFILE = {
    "channels": [
        {"name": "gpu", "source_table": "power_rail_samples", "source_key": "gpu", "channel_role": "component",
         "boundary": "GPU compute rail"},
        {"name": "cpu_p", "source_table": "power_rail_samples", "source_key": "cpu_p", "channel_role": "component",
         "boundary": "CPU P cores"},
        {"name": "sys_total", "source_table": "power_rail_samples", "source_key": "sys_total",
         "channel_role": "aggregate", "boundary": "total"},
    ],
    "sensors": [
        {"name": "zone_gpu", "source_table": "thermal_samples_v2", "zone_type": "acpitz", "zone_index": 5},
        {"name": "gpu_temp", "source_table": "gpu_samples", "gpu_index": 0},
    ],
}

R_TRUE, TAU_TRUE, T_IDLE, P_IDLE_W = 0.5, 300.0, 50.0, 14.0
T0 = 1_800_000_000_000_000_000
HZ = 2.0


def make_store(path, steps, hold_s=1600.0, pre_s=120.0, tail_s=600.0, noise=0.0, seed=0):
    """steps: list of dicts(level, dp_w, tokens, drift_w_per_s=0, interaction=0). One session per step."""
    rng = np.random.default_rng(seed)
    con = sqlite3.connect(path)
    con.executescript(DDL)
    con.execute("INSERT INTO thermal_zones VALUES (6, 'acpitz', 5)")
    con.executemany("INSERT INTO power_rails VALUES (?, ?)", [(8, "gpu"), (5, "cpu_p"), (2, "sys_total")])
    t_start = T0
    for i, st in enumerate(steps):
        sid, run_id = i + 1, i + 1
        dur = pre_s + hold_s + tail_s
        t = np.arange(0, dur, 1 / HZ)
        ns = t_start + (t * 1e9).astype(np.int64)
        on = (t >= pre_s) & (t < pre_s + hold_s)
        dp = np.where(on, st["dp_w"] + st.get("drift_w_per_s", 0.0) * (t - pre_s), 0.0)
        # exact first-order response to piecewise-constant dp
        rise = np.zeros(len(t))
        for k in range(len(t) - 1):
            a = np.exp(-(1 / HZ) / TAU_TRUE)
            rise[k + 1] = rise[k] * a + R_TRUE * dp[k] * (1 - a)
        rise = rise + st.get("interaction", 0.0) * rise ** 2
        temp = T_IDLE + rise + noise * rng.standard_normal(len(t))
        p_mw = (P_IDLE_W + dp) * 1e3
        cpu_mw = np.full(len(t), 2000.0) + np.where(on, 300.0, 0.0)
        s0, s1 = int(ns[on][0]), int(ns[on][-1])
        con.execute("INSERT INTO te_session VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, int(ns[0]), int(ns[-1]), s0, s1, int(pre_s * 1e9), "closed", "timed_out",
                     "step%d" % sid, "calibration_steps", "{}", "test"))
        con.execute("INSERT INTO runs VALUES (?,?,?,?,?)", (run_id, s0 - 5_000_000, s1 + 5_000_000,
                                                         st["tokens"], "linear"))
        span = "span%d" % sid
        con.execute("INSERT INTO spans VALUES (?,?,?,?,?,?,?,?)",
                    (span, None, "thermal_session", "calibration_step", "calibration_step:1", s0, s1, "closed"))
        for k, v, typ in (("channel", "gpu", "string"), ("level", "%.1f" % st["level"], "float"),
                          ("hold_s", "%.1f" % hold_s, "float"), ("hold_achieved", "true", "bool")):
            con.execute("INSERT INTO span_attributes (span_id, key, value_text, value_type) VALUES (?,?,?,?)",
                        (span, k, v, typ))
        inside = (ns >= s0 - 5_000_000) & (ns <= s1 + 5_000_000)
        for j in range(len(t)):
            if inside[j]:
                con.execute("INSERT INTO thermal_samples_v2 (run_id, zone_id, timestamp_ns, temp_celsius, "
                            "quality_flag) VALUES (?,?,?,?, 'VALID')", (run_id, 6, int(ns[j]), float(temp[j])))
                con.execute("INSERT INTO power_rail_samples (run_id, timestamp_ns, interval_ns, rail_id, power_mw) "
                            "VALUES (?,?,?,?,?)", (run_id, int(ns[j]), 500_000_000, 8, float(p_mw[j])))
                con.execute("INSERT INTO power_rail_samples (run_id, timestamp_ns, interval_ns, rail_id, power_mw) "
                            "VALUES (?,?,?,?,?)", (run_id, int(ns[j]), 500_000_000, 5, float(cpu_mw[j])))
                con.execute("INSERT INTO gpu_samples (run_id, gpu_index, sample_end_ns, temperature_c) "
                            "VALUES (?,?,?,?)", (run_id, 0, int(ns[j]), int(round(temp[j]))))
            else:
                con.execute("INSERT INTO te_thermal_samples (session_id, zone_id, timestamp_ns, temp_celsius, "
                            "quality_flag) VALUES (?,?,?,?, 'VALID')", (sid, 6, int(ns[j]), float(temp[j])))
                con.execute("INSERT INTO te_power_rail_samples (session_id, rail_id, timestamp_ns, interval_ns, "
                            "power_mw, quality_flag) VALUES (?,?,?,?,?, 'VALID')",
                            (sid, 8, int(ns[j]), 500_000_000, float(p_mw[j])))
                con.execute("INSERT INTO te_power_rail_samples (session_id, rail_id, timestamp_ns, interval_ns, "
                            "power_mw, quality_flag) VALUES (?,?,?,?,?, 'VALID')",
                            (sid, 5, int(ns[j]), 500_000_000, float(cpu_mw[j])))
                con.execute("INSERT INTO te_gpu_temp_samples (session_id, gpu_index, timestamp_ns, temperature_c, "
                            "source, quality_flag) VALUES (?,?,?,?, 'test', 'VALID')",
                            (sid, 0, int(ns[j]), int(round(temp[j]))))
        con.execute("INSERT INTO te_idle_window (session_id, phase, sensor_name, median_value, mad_value, "
                    "sample_count) VALUES (?, 'pre', 'zone:6', ?, 0.05, 240)", (sid, T_IDLE))
        con.execute("INSERT INTO te_idle_window (session_id, phase, sensor_name, median_value, mad_value, "
                    "sample_count) VALUES (?, 'pre', 'gpu:0', ?, 0.0, 240)", (sid, T_IDLE))
        con.execute("INSERT INTO te_idle_window (session_id, phase, channel_name, median_value, mad_value, "
                    "sample_count) VALUES (?, 'pre', 'rail:8', ?, 50, 240)", (sid, P_IDLE_W * 1e3))
        con.execute("INSERT INTO te_idle_window (session_id, phase, channel_name, median_value, mad_value, "
                    "sample_count) VALUES (?, 'pre', 'rail:5', 2000, 20, 240)", (sid,))
        t_start = int(ns[-1]) + 60_000_000_000
    con.commit()
    con.close()


def calib_config():
    return {
        "machine_profile": "test", "channel": "gpu", "component_channels": ["gpu", "cpu_p"],
        "settling_sensor": "zone_gpu", "fit_sensors": ["zone_gpu", "gpu_temp"],
        "resolution_c": {"default": 0.1, "gpu_temp": 1.0},
        "expected_completion_tokens": {1: 1000, 2: 2000, 4: 4000},
        "bin_s": 1.0, "tau_guess_s": 200.0, "max_interval_s": {"power": 1.0, "temperature": 1.0},
        "rules": {"baseline_s": 60, "steady_power": {"window_fraction": 0.667, "spread_percentiles": [5, 95],
                                                     "max_rel": 0.10},
                  "settled": {"window_s": 300, "max_slope_c_per_min": 0.1, "hold_s": 120},
                  "excitation_factor": 10, "coverage_min": 0.95, "main_change_min_share": 0.5,
                  "min_steps_per_channel": 3, "linearity_max_rel": 0.10, "repeatability_max_rel": 0.10,
                  "noise_k": 3},
    }
