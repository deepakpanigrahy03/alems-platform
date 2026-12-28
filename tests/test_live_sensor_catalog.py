"""The recorder saves the live reader's sensor list when the install file (hw_config.json) has none."""
import json

import pytest

from alems_sdk.thermal_catalog import catalog_sha256, descriptor
from core.recording import session as cs
from extensions.thermal_exposure import idle_session as ids
from tests.test_idle_session import FAST, _one_run, _readers, _rec, store  # noqa: F401  (store is a fixture)


def _chip(name):
    return descriptor("hwmon:k10temp:%s@x" % name, "sensor", "sysfs_hwmon", "millidegree_c", name, "strong",
                      "SensorReader", scope="package")


class _Reader:
    """A platform reader with two chip sensors, as every reader behind the ABC describes itself."""

    def get_name(self):
        return "SensorReader"

    def describe_sensors(self):
        return [_chip("Tctl"), _chip("Tccd1")]

    def read_sensors(self):
        return {d["id"]: 50.0 for d in self.describe_sensors()}


def _live():
    descs = _Reader().describe_sensors()
    return catalog_sha256(descs), 2, descs


def _record(store, monkeypatch, installed):
    monkeypatch.setattr(ids, "_catalog_snapshot_row", lambda: installed)
    rec = _rec(store, _readers(), {"idle": dict(FAST, measure=False)})
    rec.live_catalog = _live
    _one_run(rec)
    return store.execute("SELECT catalog_sha256, catalog_json FROM te_sensor_catalog").fetchall()


def test_live_list_is_saved_when_the_install_file_has_none(store, monkeypatch, caplog):  # noqa: F811
    rows = _record(store, monkeypatch, None)
    assert len(rows) == 1 and rows[0][0] == _live()[0]
    assert {d["id"] for d in json.loads(rows[0][1])} == {_chip("Tctl")["id"], _chip("Tccd1")["id"]}
    assert "detect_thermal.py" in caplog.text


def test_installed_list_is_kept_unchanged(store, monkeypatch):  # noqa: F811
    rows = _record(store, monkeypatch, ("installed", 2, "[]", "now"))
    assert [tuple(r) for r in rows] == [("installed", "[]")]


def test_list_is_saved_even_when_another_preparation_step_fails(store, monkeypatch):  # noqa: F811
    def broken(self):
        raise RuntimeError("no profile")
    monkeypatch.setattr(ids.IdleSession, "_resolve_names", broken)
    assert len(_record(store, monkeypatch, None)) == 1


@pytest.mark.parametrize("cfg, want", [({}, _live()[0]), ({"thermal_sensors": {"catalog_sha256": "abc"}}, "abc")])
def test_samples_carry_the_hash_of_the_list_in_use(tmp_path, monkeypatch, cfg, want):
    from core.readers.factory import ReaderFactory
    path = tmp_path / "hw_config.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setattr(cs, "_HW_CONFIG", path)
    monkeypatch.setattr(ReaderFactory, "get_thermal_reader", classmethod(lambda cls, *a, **k: _Reader()))
    assert {r["catalog_sha256"] for r in cs._catalog_sensors({})()} == {want}
    assert cs.live_catalog()[0] == _live()[0]
