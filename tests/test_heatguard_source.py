"""heatguard-backed guard source: headroom from chip sensors, components only at their limit, used only when needed."""
import types

import pytest

from core.safety import heatguard_source as H

Q = {"fresh": "fresh", "failed": "failed", "invalid": "invalid"}


def r(sensor, temp, quality="fresh", kind="chip", limit=None):
    return types.SimpleNamespace(sensor=sensor, temp_c=temp, quality=quality, kind=kind, limit_c=limit)


class Hg(object):
    def __init__(self, rows):
        self.rows = rows

    def read(self):
        if isinstance(self.rows, Exception):
            raise self.rows
        return list(self.rows)


class Src(object):
    def __init__(self, rows):
        self.rows = rows

    def read(self, now):
        return list(self.rows)


def test_chip_headroom_is_stop_minus_temperature():
    s = H.HeatguardSource(Hg([r("pmu.tdie7", 43.5), r("pmu.tdie2", 42.1)]), 95.0, "mac", Q)
    out = s.read(1)
    assert [o["headroom_c"] for o in out] == [51.5, 52.9]
    assert all(o["source"] == "heatguard" and o["quality"] == "fresh" for o in out)


def test_chip_without_value_is_never_fresh():
    out = H.HeatguardSource(Hg([r("pmu.tdie1", None, "fresh")]), 95.0, "mac", Q).read(1)
    assert out[0]["headroom_c"] is None and out[0]["quality"] == "failed"


def test_component_reports_only_at_its_limit():
    below = H.HeatguardSource(Hg([r("macos.thermal_pressure", 0, kind="component", limit=2)]), 95.0, "mac", Q).read(1)
    at = H.HeatguardSource(Hg([r("macos.thermal_pressure", 2, kind="component", limit=2)]), 95.0, "mac", Q).read(1)
    assert below == []
    assert at[0]["headroom_c"] == 0.0 and at[0]["quality"] == "fresh"


def test_backend_failure_is_one_failed_reading():
    out = H.HeatguardSource(Hg(RuntimeError("iohid")), 95.0, "mac", Q).read(1)
    assert len(out) == 1 and out[0]["quality"] == "failed"


def test_auto_adds_only_when_no_fresh_source():
    built = H.HeatguardSource(Hg([]), 95.0, "mac", Q)
    none_fresh = [Src([{"quality": "failed", "headroom_c": None}])]
    assert H.add_if_needed({}, none_fresh, 1, builder=lambda: built) == "added" and none_fresh[-1] is built
    fresh = [Src([{"quality": "fresh", "headroom_c": 40.0}])]
    assert H.add_if_needed({}, fresh, 1, builder=lambda: built) == "not_needed" and len(fresh) == 1


def test_off_and_require():
    srcs = [Src([])]
    assert H.add_if_needed({"heatguard": {"mode": "off"}}, srcs, 1, builder=lambda: 1 / 0) == "off"
    with pytest.raises(RuntimeError):
        H.add_if_needed({"heatguard": {"mode": "require"}}, [Src([])], 1, builder=lambda: None)
    assert H.add_if_needed({}, [Src([])], 1, builder=lambda: None) == "unavailable"


def test_profile_value_forms():
    assert H._value({"value": 95.0, "provenance": "inferred"}) == 95.0
    assert H._value(92) == 92.0 and H._value(True) is None and H._value(None) is None
