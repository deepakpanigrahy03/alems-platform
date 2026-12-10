"""Spec 46.12 part 2: loaded idle calibration and the start gate wait."""
import core.campaign.gate as g


class Clock(object):
    """Fake clock: sleep advances time, readings follow a script."""

    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def wall(self):
        return 1000.0 + self.t

    def sleep(self, s):
        self.t += s


class Api(object):
    """Fake heatguard.api: temperature as a function of fake time."""

    def __init__(self, clock, temp_at, stale=False):
        self.c, self.f, self.stale = clock, temp_at, stale

    def hottest_now(self):
        w = self.c.wall() - (30 if self.stale else 0)
        return {"hottest_c": self.f(self.c.t), "sensor": "x", "wall": w}


def test_calibrate_median_and_spread():
    c = Clock()
    temps = iter([60, 62, 61] * 100)
    r = g.calibrate(Api(c, lambda t: next(temps)), c, 300, 30, 5)
    assert r["ok"] and r["idle_c"] == 61 and r["spread_c"] == 2 and r["n"] == 6


def test_calibrate_fails_on_stale_readings():
    c = Clock()
    r = g.calibrate(Api(c, lambda t: 60, stale=True), c, 1, 30, 5)
    assert not r["ok"]


def test_gate_value_never_above_cap():
    assert g.gate_value({"start_cap_c": 80}, 72.0, 3.0) == (75.0, "calibrated")
    assert g.gate_value({"start_cap_c": 65}, 72.0, 3.0) == (65.0, "calibrated")
    assert g.gate_value({"start_cap_c": 80}, None, 3.0, manual=52) == (52.0, "manual")
    assert g.gate_value({}, 60.0, 3.0)[0] is None            # no cap: hold
    assert g.gate_value({"start_cap_c": 80}, None, 3.0)[0] is None   # no idle: hold


def test_wait_passes_after_hold():
    c, notes = Clock(), []
    why = g.wait_for(Api(c, lambda t: 70 if t < 100 else 50), c, 55, 120, lambda k, **f: notes.append(k))
    assert why is None and notes[-1] == "gate_passed" and c.t >= 220


def test_wait_logs_warns_and_never_times_out_by_default():
    c, notes = Clock(), []
    why = g.wait_for(Api(c, lambda t: 70 if t < 4000 else 50), c, 55, 10, lambda k, **f: notes.append(k))
    assert why is None
    assert notes.count("gate_warning") == 1 and notes.count("gate_wait") >= 60


def test_wait_holds_at_max_wait_and_on_stale():
    c = Clock()
    assert g.wait_for(Api(c, lambda t: 50, stale=True), c, 55, 10, lambda k, **f: None, max_wait_s=600)
