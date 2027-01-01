"""Known answer tests of the thermal subject: law catalog, trust laws on a hand built store, platform identification,
law summaries, schema version, and (when HeatSpan is installed) the accounting adapter."""
import json
import math
import sqlite3

import pytest

from core.validation import thermal_laws as tl
from core.validation import thermal_platforms as tp

S = 1000 * 10 ** 9          # session start, ns
NS = 10 ** 9


def _store(tmp_path, zones=True):
    """One session, two runs (t0 at 70 s and 300 s), zone or die probe samples at 20 Hz, one recorder sample inside
    run 1, a gap check that fails, a throttle counter that moves across run 2."""
    path = tmp_path / "s.db"
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE runs(run_id INTEGER PRIMARY KEY, hw_id);
    CREATE TABLE run_boundary_reads(run_id, mark, mark_wall_ns);
    CREATE TABLE te_session(session_id, status, start_ns, end_ns, workload_start_ns, workload_end_ns, prev_session_id);
    CREATE TABLE te_session_check(session_id, check_name, result, value, threshold);
    CREATE TABLE te_thermal_samples(session_id, zone_id, timestamp_ns, temp_celsius, quality_flag);
    CREATE TABLE te_sensor_samples(sample_id INTEGER PRIMARY KEY, session_id, catalog_id, timestamp_ns, temp_celsius,
                                   quality_flag, catalog_sha256);
    CREATE TABLE te_sensor_catalog(catalog_sha256, schema_version, catalog_json, first_seen_utc);
    CREATE TABLE te_signal_samples(session_id, signal_id, timestamp_ns, value_int);
    CREATE TABLE thermal_samples_v2(run_id, zone_id, temp_celsius, quality_flag);
    CREATE TABLE thermal_zones(zone_id, canonical_role);
    CREATE TABLE gpu_samples(run_id, sm_clock_mhz, util_gpu_pct);
    CREATE TABLE goal_attempt(goal_id, attempt_id, run_id, attempt_number, is_winning, outcome, started_at_ns,
                              finished_at_ns);
    CREATE TABLE te_idle_window(session_id, phase, channel_name, median_value, unit, method_id);
    """)
    c.execute("INSERT INTO te_idle_window VALUES (1, 'pre', 'zone:1', 49.5, 'C', 'idle_window_median_v1')")
    c.execute("INSERT INTO te_session VALUES (1, 'closed', ?, ?, ?, ?, NULL)", (S, S + 600 * NS, S + 60 * NS, S + 540 * NS))
    for run, a, b in ((1, 70, 250), (2, 300, 520)):
        c.execute("INSERT INTO runs VALUES (?, 1)", (run,))
        c.execute("INSERT INTO run_boundary_reads VALUES (?, 't0', ?), (?, 't1', ?)", (run, S + a * NS, run, S + b * NS))
        c.execute("INSERT INTO gpu_samples VALUES (?, 2400, 90)", (run,))
        c.execute("INSERT INTO goal_attempt VALUES (?, ?, ?, 1, ?, ?, ?, ?)",
                  (10 + run, 100 + run, run, run == 1, "success" if run == 1 else "failure", S + a * NS, S + b * NS))
    c.execute("INSERT INTO te_session_check VALUES (1, 'gap_sensors', 'fail', 300, 100)")
    cat = [{"id": "die1", "kind": "sensor", "scope": "die"}, {"id": "ssd", "kind": "sensor", "scope": "storage"}]
    c.execute("INSERT INTO te_sensor_catalog VALUES ('h', 2, ?, 'x')", (json.dumps(cat),))
    for i in range(0, 600 * 20):
        t = i / 20.0
        if 70 <= t < 250 and t != 100.0:          # zones pause inside run 1, except one sample at 100 s
            continue
        y = 50 + 20 * math.sin(math.pi * min(1.0, max(0.0, (t - 300) / 220)))
        if zones:
            c.execute("INSERT INTO te_thermal_samples VALUES (1, 1, ?, ?, 'VALID')", (S + int(t * NS), y))
        else:
            c.execute("INSERT INTO te_sensor_samples(session_id, catalog_id, timestamp_ns, temp_celsius, quality_flag) "
                      "VALUES (1, 'die1', ?, ?, 'VALID'), (1, 'ssd', ?, 99, 'VALID')", (S + int(t * NS), y, S + int(t * NS)))
    for t, v in ((65, 0), (69, 0), (295, 0), (299, 0), (521, 500), (525, 500)):
        c.execute("INSERT INTO te_signal_samples VALUES (1, 'nvml:gpu0:reason_ns:sw_power_cap', ?, ?)", (S + t * NS, v))
    c.commit()
    c.close()
    return str(path)


def _rows(path, law_id):
    conn = tl.open_ro(path)
    for law, rows, err in tl.evaluate_all(conn, tl.load_catalog(), [1, 2], only=law_id):
        assert err is None, err
        return {k: (l, r, st) for k, l, r, st, _ in rows}


def test_catalog_complete_and_ids_unique():
    cat = tl.load_catalog()
    ids = [law["id"] for law in cat["laws"]]
    assert len(ids) == len(set(ids))
    for law in cat["laws"]:
        assert {"id", "spec_id", "group", "rule", "name", "scope", "op", "tolerance", "unit", "sql"} <= set(law)
        assert law["op"] in ("=", "<=")
    assert {"stop_c", "start_c", "start_age_ns", "start_span_ns"} <= set(tl.levels(cat))


def test_recording_laws_on_known_store(tmp_path):
    path = _store(tmp_path)
    allow = tl.levels(tl.load_catalog())["handover_gap_ms"]          # HeatSpan gap limit, in ms (B29)
    assert _rows(path, "recorder_gaps")[1][2] == (tl.FAIL if 300 > max(100, allow) else tl.HOLD)                 # gap 300 ms against 100 ms
    inside = _rows(path, "no_samples_inside_run")
    assert inside[1][0] == 0 and inside[1][2] == tl.HOLD               # the one sample at 100 s
    assert inside[2][0] == 0 and inside[2][2] == tl.HOLD                                            # run 2 is recorded throughout


def test_recorder_gap_beyond_the_allowance_fails(tmp_path):
    """H1: a gap longer than max(its threshold, the hand over allowance) fails."""
    path = _store(tmp_path)
    allow = tl.levels(tl.load_catalog())["handover_gap_ms"]
    c = sqlite3.connect(path)
    c.execute("INSERT INTO te_session_check VALUES (1, 'gap_zones', 'fail', ?, 100)", (allow + 500,))
    c.commit()
    c.close()
    assert _rows(path, "recorder_gaps")[1][2] == tl.FAIL


def test_run_without_readings_fails(tmp_path):
    """H5 (v1.12): a run with no reading from either recorder fails; every other run holds."""
    path = _store(tmp_path)
    c = sqlite3.connect(path)
    for tab in ("te_thermal_samples", "te_sensor_samples"):
        c.execute("DELETE FROM %s WHERE timestamp_ns >= ? AND timestamp_ns < ?" % tab, (S + 70 * NS, S + 250 * NS))
    c.execute("DELETE FROM thermal_samples_v2 WHERE run_id = 1")
    c.commit()
    c.close()
    inside = _rows(path, "no_samples_inside_run")
    assert inside[1][0] == 1 and inside[1][2] == tl.FAIL
    assert inside[2][2] == tl.HOLD


def test_every_law_has_a_plain_label():
    for law in tl.load_catalog()["laws"]:
        assert law.get("plain") and law.get("says") and len(law["plain"].split()) <= 3, law["id"]


def test_every_law_says_what_a_failure_means():
    for law in tl.load_catalog()["laws"]:
        assert law.get("failed") and law.get("effect"), law["id"]


def test_throttle_counter_moves_only_across_run_2(tmp_path):
    rows = _rows(_store(tmp_path), "no_gpu_throttle")
    assert rows[1][2] == tl.UNCHECKED                                  # other four counters absent: not checked
    assert rows[2][2] == tl.UNCHECKED


def test_start_temperature_zones_and_die_probes(tmp_path):
    z = _rows(_store(tmp_path), "start_temperature")
    assert abs(z[1][0] - 50.0) < 0.01                                  # last second before t0 = 70 s
    (tmp_path / "die").mkdir()
    d = _rows(_store(tmp_path / "die", zones=False), "start_temperature")
    assert abs(d[1][0] - 50.0) < 0.01                                  # die probe only; the 99 C SSD never counts


def test_platform_identification():
    profs = {"gb10": {"platform": "gb10", "identity": {"gpu_names": ["NVIDIA GB10"]}, "values": {}},
             "x86-intel": {"platform": "x86-intel", "identity": {"requires": {"os": ["linux"], "arch": ["x86_64"],
                                                                              "hwmon_devices": ["coretemp"]}}, "values": {}}}
    assert tp.identify(profs, tp.facts({"gpu_model": "NVIDIA GB10"}))[0] == "gb10"
    f = tp.facts({"cpu_vendor": "", "cpu_model": "11th Gen Intel(R) Core(TM) i7", "cpu_architecture": "x86_64",
                  "kernel_version": "6.8"})
    assert tp.identify(profs, f)[0] == "x86-intel" and "hwmon coretemp from cpu_model" in f["_inferred"]
    amd = tp.facts({"cpu_model": "AMD EPYC", "cpu_architecture": "x86_64", "kernel_version": "6.8"})
    assert tp.identify(profs, amd)[0] is None                         # no AMD profile: generic, never borrowed


def test_summary_ranks_failures_without_values():
    law = {"id": "x", "unit": "", "op": "=", "tolerance": 0}
    rows = [(1, None, None, tl.FAIL, None), (2, 5.0, 1.0, tl.FAIL, 4.0)]
    assert tl.summary(law, rows)[2] == 2 and "run 2" in tl.summary(law, rows)[4]
    assert tl.summary(law, rows[:1])[2] == 1


def test_schema_version_ignores_other_series(tmp_path):
    from core.cli.show_thermal import schema_of
    c = sqlite3.connect(tmp_path / "m.db")
    c.execute("CREATE TABLE migration_history(id INTEGER PRIMARY KEY, name TEXT)")
    c.executemany("INSERT INTO migration_history(name) VALUES (?)",
                  [("v147_a.sql",), ("v148_b.sql",), ("v9000_c.sql",), ("v90002_d.sql",), ("s028_e.sql",)])
    assert schema_of(c) == 148


def test_heatspan_adapter_on_known_store(tmp_path):
    pytest.importorskip("heatspan")
    from core.validation import thermal_account as ta
    path = _store(tmp_path)
    conn = tl.open_ro(path)
    acc, info = ta.account(conn, 1, [1, 2])
    assert acc.cycling >= 0 and info["notes"][0].startswith("temperature source: thermal zones")
    assert {v.id for v in acc.laws} >= {"A1", "A3", "A4"}
