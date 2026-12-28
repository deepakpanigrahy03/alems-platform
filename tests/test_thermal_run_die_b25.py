"""B25: die sensor accounting merges the in run readings (te_v_sensor_timeline, source_phase 'run')."""
import sqlite3

from core.validation import thermal_account as ta


def _store(with_view=True):
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE te_thermal_samples (session_id, zone_id, timestamp_ns, temp_celsius, quality_flag)")
    c.execute("CREATE TABLE te_sensor_samples (session_id, catalog_id, timestamp_ns, temp_celsius, quality_flag)")
    # between runs: 0 to 10 s; the run is 10 to 20 s and has no session rows (the recorder hands over)
    c.executemany("INSERT INTO te_sensor_samples VALUES (1, 'iokit:A', ?, 50.0, 'VALID')", [(i * 10**9,) for i in range(10)])
    if with_view:
        c.execute("CREATE TABLE ts (run_id, catalog_id, timestamp_ns, temp_celsius, quality_flag, source_phase)")
        c.executemany("INSERT INTO ts VALUES (7, 'iokit:A', ?, 60.0, NULL, 'run')", [(i * 10**9,) for i in range(10, 20)])
        c.execute("INSERT INTO ts VALUES (8, 'iokit:A', 30000000000, 70.0, NULL, 'run')")       # another session's run
        c.execute("CREATE VIEW te_v_sensor_timeline AS SELECT * FROM ts")
    return c


def test_in_run_die_readings_fill_the_run(monkeypatch):
    monkeypatch.setattr(ta, "die_sensors", lambda conn: ["iokit:A"])
    rows, src = ta.samples(_store(), 1, (7,))
    t = [r[0] // 10**9 for r in rows]
    assert t == list(range(20)), t                         # no hole inside the run
    assert all(r[3] for r in rows)                         # run rows without a quality word are valid
    assert "in run 10" in src
    assert 30 not in t                                     # only this session's runs


def test_no_view_keeps_the_old_reading(monkeypatch):
    monkeypatch.setattr(ta, "die_sensors", lambda conn: ["iokit:A"])
    rows, src = ta.samples(_store(with_view=False), 1, (7,))
    assert len(rows) == 10 and "in run" not in src
