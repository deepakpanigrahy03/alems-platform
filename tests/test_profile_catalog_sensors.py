"""Machine profiles may name catalog sensors (x86 hwmon, Apple Silicon dies, GB10 board sensors)."""
import os
import sqlite3
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from extensions.thermal_exposure import profile_loader as PL  # noqa: E402
from extensions.thermal_exposure.analysis import series as S  # noqa: E402

CAT = {"rails": {}, "domains": {"package-0": (1, "uj", 1)}, "zones": {}, "gpu": False,
       "sensor_facts": {"sha": "abc", "facts": {
           "hwmon:coretemp:package_id_0@coretemp.0": {"interface_resolution_c": 1.0, "observed_step_c": 1.0,
                                                      "observed_status": "measured"}}}}


def _profile(sensor):
    return {"profile_id": "cpu_x86_test", "main_channel": "pkg", "main_sensor": sensor["name"],
            "channels": [{"name": "pkg", "source_table": "energy_sample_domains", "source_key": "package-0",
                          "unit": "uJ", "measurement_kind": "energy_counter", "channel_role": "component",
                          "boundary": "CPU package", "meaning": "RAPL package"}],
            "sensors": [sensor]}


def test_catalog_sensor_accepted_with_role_and_resolution():
    s = {"name": "cpu_package", "source_table": "catalog", "catalog_id": "hwmon:coretemp:package_id_0@coretemp.0",
         "canonical_role": "CPU_PACKAGE", "valid_min_c": -10.0, "valid_max_c": 125.0}
    crow, srow = PL.build_rows(_profile(s), "sha", CAT)
    row = srow[0]
    assert row[3] == "catalog" and row[7] == "CPU_PACKAGE" and row[9] == 1.0 and row[-1] == s["catalog_id"]
    assert len(row) == PL._INSERT_SENSOR_CATALOG.count("?") == PL._INSERT_SENSOR.count("?") + 1


@pytest.mark.parametrize("change,msg", [
    ({"catalog_id": None}, "needs catalog_id"),
    ({"catalog_id": "hwmon:k10temp:tctl@k10temp.0"}, "not discovered"),
    ({"canonical_role": None}, "needs canonical_role"),
])
def test_catalog_sensor_rejected(change, msg):
    s = {"name": "cpu_package", "source_table": "catalog", "catalog_id": "hwmon:coretemp:package_id_0@coretemp.0",
         "canonical_role": "CPU_PACKAGE", "valid_min_c": -10.0, "valid_max_c": 125.0}
    s.update(change)
    with pytest.raises(PL.ProfileError, match=msg):
        PL.build_rows(_profile(s), "sha", CAT)


def test_insert_sensor_row_fits_table(tmp_path):
    con = sqlite3.connect(str(tmp_path / "t.db"))
    con.execute("CREATE TABLE te_channel (machine_profile)")
    con.execute("CREATE TABLE te_sensor (sensor_id INTEGER PRIMARY KEY, machine_profile, profile_sha256, sensor_name, "
                "source_table, zone_type, zone_index, gpu_index, canonical_role, unit, nominal_resolution_c, "
                "valid_min_c, valid_max_c, expected_update_interval_ms, expected_update_interval_source, is_main, "
                "loaded_at_utc, interface_resolution_c, observed_step_c, resolution_status, catalog_sha256, catalog_id)")
    s = {"name": "cpu_package", "source_table": "catalog", "catalog_id": "hwmon:coretemp:package_id_0@coretemp.0",
         "canonical_role": "CPU_PACKAGE", "valid_min_c": -10.0, "valid_max_c": 125.0}
    _, srow = PL.build_rows(_profile(s), "sha", CAT)
    PL.write_rows(con.execute, "cpu_x86_test", [], srow)
    assert con.execute("SELECT catalog_id FROM te_sensor").fetchone()[0] == s["catalog_id"]


def test_old_table_without_catalog_column(tmp_path):
    """A store from before e005: zone sensors still load; a catalog sensor is refused with a clear message."""
    con = sqlite3.connect(str(tmp_path / "old.db"))
    con.execute("CREATE TABLE te_channel (machine_profile)")
    con.execute("CREATE TABLE te_sensor (sensor_id INTEGER PRIMARY KEY, machine_profile, profile_sha256, sensor_name, "
                "source_table, zone_type, zone_index, gpu_index, canonical_role, unit, nominal_resolution_c, "
                "valid_min_c, valid_max_c, expected_update_interval_ms, expected_update_interval_source, is_main, "
                "loaded_at_utc, interface_resolution_c, observed_step_c, resolution_status, catalog_sha256)")
    zone_row = ("p", "sha", "z0", "thermal_samples_v2", "acpitz", 0, None, "SOC", "C", 0.1, -10.0, 125.0, None, None,
                1, "now", None, None, "typed_unverified", None, None)
    PL.write_rows(con.execute, "p", [], [zone_row])
    assert con.execute("SELECT COUNT(*) FROM te_sensor").fetchone()[0] == 1
    with pytest.raises(PL.ProfileError, match="no catalog_id column"):
        PL.write_rows(con.execute, "p", [], [zone_row[:-1] + ("hwmon:x",)])


def test_series_reads_catalog_sensor_in_runs_and_between(tmp_path):
    con = sqlite3.connect(str(tmp_path / "rec.db"))
    con.executescript("""
    CREATE TABLE te_session (session_id INTEGER PRIMARY KEY, start_ns, end_ns, workload_start_ns, workload_end_ns,
      pre_window_ns, status, cooldown_status, profile_id, pacing_plugin, pacing_params_json, machine_profile);
    CREATE TABLE runs (run_id INTEGER PRIMARY KEY, start_time_ns, end_time_ns, completion_tokens, workflow_type);
    CREATE TABLE thermal_samples (run_id, timestamp_ns, sensors_json, sensor_quality_json, catalog_sha256);
    CREATE TABLE te_sensor_samples (session_id, catalog_id, timestamp_ns, temp_celsius, quality_flag, catalog_sha256);
    CREATE VIEW te_v_sensor_timeline AS
      SELECT 'run' AS source_phase, t.run_id AS run_id, NULL AS session_id, j.key AS catalog_id,
             t.timestamp_ns AS timestamp_ns, j.value AS temp_celsius,
             json_extract(t.sensor_quality_json, '$."' || j.key || '"') AS quality_flag
      FROM thermal_samples t, json_each(t.sensors_json) j WHERE t.sensors_json IS NOT NULL
      UNION ALL SELECT 'between', NULL, session_id, catalog_id, timestamp_ns, temp_celsius, quality_flag
      FROM te_sensor_samples;
    """)
    cid = "applesilicon:die:pcpu0"
    con.execute("INSERT INTO te_session VALUES (1, 0, 100, 10, 50, 10, 'closed', NULL, 'p', 'x', '{}', 'm')")
    con.execute("INSERT INTO runs VALUES (1, 10, 50, NULL, 'linear')")
    for t in (20, 30, 40):
        con.execute("INSERT INTO thermal_samples VALUES (1, ?, ?, NULL, 'abc')", (t, '{"%s": %d}' % (cid, 60 + t // 10)))
    for t, v in ((5, 55.0), (60, 58.0)):
        con.execute("INSERT INTO te_sensor_samples VALUES (1, ?, ?, ?, 'VALID', 'abc')", (cid, t, v))
    ser = S.load(con, 1, "catalog:" + cid)
    # 46.18t: since c5ab8c9 per-run samples only fill recorder gaps longer than fill_gap_s (default 0.2 s);
    # this gap is 55 ns, so the default keeps the recorder rows only
    assert list(ser.t_ns) == [5, 60] and ser.fill["status"] == "not_needed"
    ser = S.load(con, 1, "catalog:" + cid, fill_gap_s=0)
    assert ser.fill["status"] == "filled_without_anchors" and ser.fill["run_kept"] == 3
    assert list(ser.t_ns) == [5, 20, 30, 40, 60] and ser.valid.all()
    assert list(ser.inside_run) == [False, True, True, True, False]
