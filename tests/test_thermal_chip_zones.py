"""A machine whose only Linux thermal zone is not a chip (a Wi-Fi card) is read from its CPU sensors instead."""
import json
import sqlite3

from core.validation import thermal_account as ta
from tests.test_thermal_subject import NS, S, _rows, _store

WIFI_C = 29.0


def _wifi_store(tmp_path, zone_role="WIFI"):
    """The known answer store with package scope CPU probes, plus one 29 C zone recorded through both recorders."""
    path = _store(tmp_path, zones=False)
    c = sqlite3.connect(path)
    c.execute("UPDATE te_sensor_catalog SET catalog_json = ?", (json.dumps(
        [{"id": "die1", "kind": "sensor", "scope": "package"}, {"id": "ssd", "kind": "sensor", "scope": "storage"}]),))
    c.execute("INSERT INTO thermal_zones VALUES (1, ?)", (zone_role,))
    c.executemany("INSERT INTO te_thermal_samples VALUES (1, 1, ?, ?, 'VALID')",
                  [(S + i * NS // 20, WIFI_C) for i in range(600 * 20)])
    c.executemany("INSERT INTO thermal_samples_v2 VALUES (?, 1, ?, 'VALID')", [(1, WIFI_C), (2, WIFI_C)])
    c.commit()
    c.close()
    return path


def test_accounting_never_reads_a_wifi_zone(tmp_path):
    rows, source = ta.samples(sqlite3.connect(_wifi_store(tmp_path)), 1)
    assert {r[2] for r in rows} == {"die1"} and max(r[1] for r in rows) > 69.0, source


def test_laws_never_read_a_wifi_zone(tmp_path):
    path = _wifi_store(tmp_path)
    assert abs(_rows(path, "start_temperature")[1][0] - 50.0) < 0.01
    assert _rows(path, "peak_below_stop")[2][0] > 69.0


def test_a_chip_or_unknown_zone_is_still_read(tmp_path):
    for role in ("SOC", "OTHER"):
        (tmp_path / role).mkdir()
        rows, source = ta.samples(sqlite3.connect(_wifi_store(tmp_path / role, role)), 1)
        assert {r[2] for r in rows} == {1} and source.startswith("thermal zones")
