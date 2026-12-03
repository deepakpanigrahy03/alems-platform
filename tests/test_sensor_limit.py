"""Tests for the sensor_limit headroom source (fake sysfs trees; no hardware)."""
import os

import pytest

from core.safety.sensor_limit import (SensorLimitConfigError, SensorLimitSource, effective_start_headroom,
                                      effective_stop_headroom, load_sensor_limit)

BLOCK = {"limit_c": 97, "start_max_c": 53, "stop_c": 93, "resume_max_c": 70, "resume_hold_s": 60,
         "zone_types": ["acpitz"], "hwmon_names": ["spbm"], "hwmon_unit": "decikelvin",
         "require_hwmon": True, "valid_min_c": 1, "valid_max_c": 150}


def _w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(str(text))


def _tree(tmp_path, zones, channels, hw_name="spbm"):
    th, hw = str(tmp_path / "thermal"), str(tmp_path / "hwmon")
    os.makedirs(th, exist_ok=True)
    os.makedirs(hw, exist_ok=True)
    for i, milli in enumerate(zones):
        _w("%s/thermal_zone%d/type" % (th, i), "acpitz")
        _w("%s/thermal_zone%d/temp" % (th, i), milli)
    _w("%s/thermal_zone9/type" % th, "other")
    _w("%s/thermal_zone9/temp" % th, 99000)
    if channels is not None:
        _w("%s/hwmon7/name" % hw, hw_name)
        for i, (label, raw) in enumerate(channels, 1):
            _w("%s/hwmon7/temp%d_input" % (hw, i), raw)
            _w("%s/hwmon7/temp%d_label" % (hw, i), label)
    return th, hw


def test_config_requires_every_key_and_order():
    cfg = load_sensor_limit(dict(BLOCK))
    assert cfg["start_max_c"] == 53.0 and cfg["hwmon_names"] == ["spbm"]
    with pytest.raises(SensorLimitConfigError, match="missing key"):
        load_sensor_limit({k: v for k, v in BLOCK.items() if k != "stop_c"})
    with pytest.raises(SensorLimitConfigError, match="start_max_c < stop_c"):
        load_sensor_limit(dict(BLOCK, start_max_c=95))
    with pytest.raises(SensorLimitConfigError, match="hwmon_unit"):
        load_sensor_limit(dict(BLOCK, hwmon_unit="kelvin"))
    with pytest.raises(SensorLimitConfigError, match="must be a number"):
        load_sensor_limit(dict(BLOCK, limit_c=True))


def test_effective_levels_take_the_stricter():
    cfg = load_sensor_limit(dict(BLOCK))
    assert effective_start_headroom(20.0, cfg) == 44.0      # 97 - 53
    assert effective_start_headroom(50.0, cfg) == 50.0      # configured floor stricter
    assert effective_stop_headroom(15.0, cfg) == 15.0       # 15 > 97 - 93
    assert effective_start_headroom(20.0, None) == 20.0


def test_decikelvin_conversion_matches_zones_and_hottest_decides(tmp_path):
    th, hw = _tree(tmp_path, [60800, 59000], [("tj_max", 33400), ("gpu", 33330), ("dla", 27290)])
    src = SensorLimitSource.build(load_sensor_limit(dict(BLOCK)), thermal_root=th, hwmon_root=hw, nvml=False)
    rs = {r["component"]: r for r in src.read(1)}
    assert "zone:9:other" not in rs
    assert rs["zone:0:acpitz"]["raw"]["temp_c"] == 60.8
    assert rs["hwmon:spbm:tj_max"]["raw"]["temp_c"] == 60.8          # 33400 / 100 - 273.2
    assert rs["hwmon:spbm:tj_max"]["headroom_c"] == pytest.approx(36.2)
    assert rs["hwmon:spbm:dla"]["quality"] == "invalid"               # -0.3 C: other unit, never decides
    fresh = [r for r in rs.values() if r["quality"] == "fresh"]
    assert min(r["headroom_c"] for r in fresh) == pytest.approx(97 - 60.8)


def test_unreadable_sensor_is_failed_not_zero(tmp_path):
    th, hw = _tree(tmp_path, ["garbage"], [("tj_max", 33400)])
    src = SensorLimitSource.build(load_sensor_limit(dict(BLOCK)), thermal_root=th, hwmon_root=hw, nvml=False)
    rs = {r["component"]: r for r in src.read(1)}
    assert rs["zone:0:acpitz"]["quality"] == "failed" and rs["zone:0:acpitz"]["headroom_c"] is None


def test_not_used_without_named_hwmon(tmp_path):
    th, hw = _tree(tmp_path, [40000], None)
    assert SensorLimitSource.build(load_sensor_limit(dict(BLOCK)), thermal_root=th, hwmon_root=hw) is None
    th, hw = _tree(tmp_path / "b", [40000], [("x", 40000)], hw_name="coretemp")
    assert SensorLimitSource.build(load_sensor_limit(dict(BLOCK)), thermal_root=th, hwmon_root=hw) is None
    src = SensorLimitSource.build(load_sensor_limit(dict(BLOCK, require_hwmon=False)),
                                  thermal_root=th, hwmon_root=hw, nvml=False)
    assert [r["component"] for r in src.read(1)] == ["zone:0:acpitz"]


def test_millicelsius_unit(tmp_path):
    th, hw = _tree(tmp_path, [], [("pkg", 61500)])
    src = SensorLimitSource.build(load_sensor_limit(dict(BLOCK, hwmon_unit="millicelsius")),
                                  thermal_root=th, hwmon_root=hw, nvml=False)
    assert src.read(1)[0]["raw"]["temp_c"] == 61.5


class _FakeNvml(object):
    NVML_TEMPERATURE_GPU = 0

    def nvmlDeviceGetHandleByIndex(self, i):
        return "h"

    def nvmlDeviceGetTemperature(self, h, kind):
        return 46

    def nvmlDeviceGetPowerUsage(self, h):
        return 11500

    def nvmlDeviceGetEnforcedPowerLimit(self, h):
        raise RuntimeError("not supported")


def test_gpu_extras_from_nvml(tmp_path):
    th, hw = _tree(tmp_path, [48000], [("tj_max", 32100)])
    src = SensorLimitSource.build(load_sensor_limit(dict(BLOCK)), thermal_root=th, hwmon_root=hw, nvml=_FakeNvml())
    src.read(1)
    assert src.sample_extras() == {"gpu_temp_c": 46.0, "gpu_power_mw": 11500.0}
