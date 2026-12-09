"""Hole fill from per-run samples, source seconds, analysis store schema 2, `alems thermal analyze`."""
import os
import sqlite3
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from extensions.thermal_exposure.analysis import exposure as X  # noqa: E402
from extensions.thermal_exposure.analysis import series as S  # noqa: E402
from extensions.thermal_exposure.analysis import store as ST  # noqa: E402

NS = 1_000_000_000
STEP = NS // 20
T0 = 1_700_000_000 * NS
END = T0 + 100 * NS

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
"""
ANCHOR_DDL = ("CREATE TABLE te_clock_anchor (anchor_id INTEGER PRIMARY KEY, session_id INTEGER, wall_ns INTEGER, "
              "mono_ns INTEGER, stepped INTEGER)")


def _temp(t):
    return 50.0 + 20.0 * np.exp(-(((t - T0) / NS) - 50.0) ** 2 / 200.0)


def _store(path, hole=(40, 60), run=(39, 61), anchors="steady", run_shift_ns=0):
    con = sqlite3.connect(str(path))
    con.executescript(DDL)
    con.execute("INSERT INTO te_session (session_id, start_ns, end_ns, pre_window_ns, status) "
                "VALUES (1, ?, ?, 0, 'closed')", (T0, END))
    con.execute("INSERT INTO runs VALUES (7, ?, ?, 10, 'linear')", (T0 + run[0] * NS, T0 + run[1] * NS))
    for t in np.arange(T0, END + 1, STEP, dtype=np.int64):
        s = (t - T0) / NS
        if not (hole[0] < s < hole[1]):
            con.execute("INSERT INTO te_thermal_samples (session_id, zone_id, timestamp_ns, temp_celsius, "
                        "quality_flag) VALUES (1, 1, ?, ?, 'VALID')", (int(t), float(_temp(t))))
        if run[0] <= s <= run[1]:
            con.execute("INSERT INTO thermal_samples_v2 (run_id, zone_id, timestamp_ns, temp_celsius, quality_flag) "
                        "VALUES (7, 1, ?, ?, 'VALID')", (int(t) + run_shift_ns, float(_temp(t))))
    if anchors is not None:
        con.execute(ANCHOR_DDL)
        for i in range(11):
            wall, mono = T0 + i * 10 * NS, 5 * NS + i * 10 * NS
            if anchors == "drift":
                wall += i * 200_000                    # 0.2 ms per anchor: spread 2 ms, median 1 ms
            if anchors == "step" and i >= 5:
                wall += 50_000_000                     # a 50 ms clock step
            con.execute("INSERT INTO te_clock_anchor (session_id, wall_ns, mono_ns, stepped) VALUES (1, ?, ?, 0)",
                        (wall, mono))
    con.commit()
    return con


def test_run_samples_used_only_inside_the_hole(tmp_path):
    s = S.load(_store(tmp_path / "r.db"), 1, "zone:1")
    assert s.fill["status"] == "filled"
    secs = (s.t_ns[s.inside_run] - T0) / NS
    assert secs.min() > 40 and secs.max() < 60
    assert np.all(np.diff(s.t_ns) == STEP)             # complete grid, no double samples at the joins
    c = S.source_cols(s, T0, END, 0.2, "temp")
    assert c["temp_from_run_s"] == pytest.approx(19.95, abs=1e-9)
    assert c["temp_from_session_s"] == pytest.approx(80.05, abs=1e-9)
    assert c["temp_missing_s"] == pytest.approx(0.0, abs=1e-9)


def test_filled_session_gives_the_same_exposure_as_a_session_without_hole(tmp_path):
    filled = S.load(_store(tmp_path / "a.db"), 1, "zone:1")
    full = S.load(_store(tmp_path / "b.db", hole=(1000, 1000)), 1, "zone:1")
    a = X.tae_terms(filled.t_ns, filled.value, filled.valid, 50.0, T0, END, 0.2, 0.7)
    b = X.tae_terms(full.t_ns, full.value, full.valid, 50.0, T0, END, 0.2, 0.7)
    assert a["tae_exact_s"] == pytest.approx(b["tae_exact_s"], rel=1e-12)
    assert a["coverage"] == pytest.approx(1.0, abs=1e-9)


def test_clock_offset_is_applied(tmp_path):
    s = S.load(_store(tmp_path / "r.db", anchors="drift", run_shift_ns=1_000_000), 1, "zone:1")
    assert s.fill["status"] == "filled"
    assert s.fill["offset_ms"] == pytest.approx(1.0)
    assert s.fill["spread_ms"] == pytest.approx(2.0)
    assert np.all(np.diff(s.t_ns) == STEP)


def test_unstable_offset_refuses_the_fill_and_keeps_the_gap(tmp_path):
    s = S.load(_store(tmp_path / "r.db", anchors="step"), 1, "zone:1")
    assert s.fill["status"] == "refused_unstable_offset"
    assert not s.inside_run.any()
    c = S.source_cols(s, T0, END, 0.2, "temp")
    assert c["temp_from_run_s"] == 0.0
    assert c["temp_missing_s"] == pytest.approx(20.0, abs=1e-9)


def test_without_anchor_table_the_fill_is_labelled(tmp_path):
    s = S.load(_store(tmp_path / "r.db", anchors=None), 1, "zone:1")
    assert s.fill["status"] == "filled_without_anchors"
    assert s.fill["offset_ms"] is None


def test_combine_status():
    assert S.combine_status(["filled", "refused_unstable_offset"]) == "refused_unstable_offset"
    assert S.combine_status(["not_needed", "filled"]) == "filled"
    assert S.combine_status(["not_needed", None]) == "not_needed"


def test_analysis_store_schema_2(tmp_path):
    con = ST.open_analysis_store(str(tmp_path / "an.db"))
    assert con.execute("SELECT value FROM te_analysis_meta WHERE key='schema_version'").fetchone()[0] == "3"
    cols = {r[1] for r in con.execute("PRAGMA table_info(te_session_result)")}
    assert {"temp_from_session_s", "temp_from_run_s", "temp_missing_s", "power_from_session_s",
            "power_from_run_s", "power_missing_s", "fill_status", "fill_offset_ms"} <= cols
    gcols = {r[1] for r in con.execute("PRAGMA table_info(te_goal_result)")}
    assert {"temp_from_session_s", "temp_from_run_s", "temp_missing_s"} <= gcols
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='te_goal_result'").fetchone()[0]
    assert "'per_completed_goal'" in sql


def test_alems_thermal_analyze_routes_to_the_analysis_cli(monkeypatch):
    from core.cli import cmd_thermal as CT
    from extensions.thermal_exposure.analysis import cli as AC
    seen = []
    monkeypatch.setattr(AC, "main", lambda argv: seen.append(argv) or 0)
    assert CT.handle_thermal(["analyze", "exposure", "--store", "x", "--out", "y"]) == 0
    assert seen == [["exposure", "--store", "x", "--out", "y"]]
