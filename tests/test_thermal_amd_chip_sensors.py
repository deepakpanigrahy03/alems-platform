"""A platform with no thermal zones and no die scope probes (AMD k10temp, scope package) still has a temperature."""
import json
import sqlite3

from core.thermal.thermal_descriptors import hwmon_scope
from core.validation import thermal_account as ta
from tests.test_thermal_subject import _rows, _store


def _amd_store(tmp_path):
    """The known answer store with its chip probe declared as k10temp is: kind sensor, scope from the driver map."""
    path = _store(tmp_path, zones=False)
    cat = [{"id": "die1", "kind": "sensor", "scope": hwmon_scope("k10temp", "Tctl")},
           {"id": "ssd", "kind": "sensor", "scope": "storage"}]
    c = sqlite3.connect(path)
    c.execute("UPDATE te_sensor_catalog SET catalog_json = ?", (json.dumps(cat),))
    c.commit()
    c.close()
    return path


def test_accounting_reads_the_cpu_package_sensor(tmp_path):
    rows, source = ta.samples(sqlite3.connect(_amd_store(tmp_path)), 1)
    assert rows and {r[2] for r in rows} == {"die1"}, source          # the SSD never counts


def test_laws_read_the_cpu_package_sensor(tmp_path):
    path = _amd_store(tmp_path)
    assert abs(_rows(path, "start_temperature")[1][0] - 50.0) < 0.01
    assert _rows(path, "peak_below_stop")[2][0] > 69.0
