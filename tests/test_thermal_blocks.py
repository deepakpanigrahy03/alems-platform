"""Block-level exposure: one window across back-to-back sessions; schema 3 upgrade of a version 2 store."""
import os
import sqlite3
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extensions.thermal_exposure.analysis import exposure as X  # noqa: E402
from extensions.thermal_exposure.analysis import exposure_run as XR  # noqa: E402
from extensions.thermal_exposure.analysis import store as ST  # noqa: E402

NS = 1_000_000_000
T0 = 1_700_000_000 * NS
STEP = NS // 20

DDL = """
CREATE TABLE te_session (session_id INTEGER PRIMARY KEY, start_ns INTEGER, end_ns INTEGER, workload_start_ns INTEGER,
  workload_end_ns INTEGER, pre_window_ns INTEGER, status TEXT, cooldown_status TEXT, profile_id TEXT,
  pacing_plugin TEXT, pacing_params_json TEXT, machine_profile TEXT);
CREATE TABLE runs (run_id INTEGER PRIMARY KEY, start_time_ns INTEGER, end_time_ns INTEGER, completion_tokens INTEGER,
  workflow_type TEXT);
CREATE TABLE thermal_samples_v2 (id INTEGER PRIMARY KEY, run_id INTEGER, zone_id INTEGER, timestamp_ns INTEGER,
  temp_celsius REAL, quality_flag TEXT);
CREATE TABLE te_thermal_samples (sample_id INTEGER PRIMARY KEY, session_id INTEGER, zone_id INTEGER,
  timestamp_ns INTEGER, temp_celsius REAL, quality_flag TEXT);
CREATE TABLE spans (span_id TEXT PRIMARY KEY, run_id INTEGER, vocabulary TEXT, kind TEXT, name TEXT, start_ns INTEGER,
  end_ns INTEGER, status TEXT, parent_span_id TEXT, session_id INTEGER);
CREATE TABLE span_attributes (attr_id INTEGER PRIMARY KEY, span_id TEXT, key TEXT, value_text TEXT, value_type TEXT);
"""


def _store(path):
    con = sqlite3.connect(str(path))
    con.executescript(DDL)
    for sid, a, b in ((1, 0, 100), (2, 100, 200)):            # two back-to-back sessions, 100 s each
        con.execute("INSERT INTO te_session (session_id, start_ns, end_ns, pre_window_ns, status) "
                    "VALUES (?, ?, ?, ?, 'closed')", (sid, T0 + a * NS, T0 + b * NS, 10 * NS))
        for t in np.arange(T0 + a * NS, T0 + b * NS + 1, STEP, dtype=np.int64):
            con.execute("INSERT INTO te_thermal_samples (session_id, zone_id, timestamp_ns, temp_celsius, "
                        "quality_flag) VALUES (?, 1, ?, 60.0, 'VALID')", (sid, int(t)))
    con.commit()
    return con


def test_block_window_spans_both_sessions(tmp_path):
    src = _store(tmp_path / "r.db")
    out = ST.open_analysis_store(str(tmp_path / "an.db"))
    cfg = {"block_windows": {"b1": [2, 1]}, "ea_ev": [0.7], "coverage_min": 0.95,
           "max_interval_s": {"power": 0.2, "temperature": 0.2},
           "idle_reference": {"mode": "fixed", "temperature_c": 47.8, "power_mw": {}}}
    rid = ST.start_run(out, "exposure", "test", cfg, "source", "sha")
    ref = XR.idle_reference(cfg)
    XR.block_results(src, out, rid, cfg, {}, ref, {}, "association_only", [], "zone:1", "soc_zone_5")
    row = out.execute("SELECT session_ids, start_ns, end_ns, tae_exact_s, complete, tae_energy_s FROM te_block_result"
                      ).fetchone()
    assert row[0] == "[1, 2]"                                 # ordered by start time
    assert row[1] == T0 + 10 * NS and row[2] == T0 + 200 * NS  # after the first pre window, to the last end
    expect = float(X.af(60.0, 0.7) - X.af(47.8, 0.7)) * 190.0
    assert row[3] == pytest.approx(expect, rel=1e-9)
    assert row[4] == 1 and row[5] is None                     # association only: no energy term


def test_version_2_store_is_upgraded_in_place(tmp_path):
    p = str(tmp_path / "an.db")
    con = ST.open_analysis_store(p)
    con.execute("DROP TABLE te_block_result")
    con.execute("UPDATE te_analysis_meta SET value='2' WHERE key='schema_version'")
    con.commit()
    con.close()
    con = ST.open_analysis_store(p)
    assert con.execute("SELECT value FROM te_analysis_meta WHERE key='schema_version'").fetchone()[0] == "3"
    assert con.execute("SELECT 1 FROM sqlite_master WHERE name='te_block_result'").fetchone()
