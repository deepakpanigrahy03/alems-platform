"""B27: the goal page radar has 12 spokes, the last one recovery exposure, read from HeatSpan's recovery window."""
from core.validation import thermal_show_html as h


def test_twelve_spokes():
    assert len(h.SPOKES) == 12 and h.SPOKES[-1][1] == "recovery_exp" and h.SPOKES[-2][1] == "recovery_fall_c"


def test_recovery_window_from_heatspan():
    assert h._recovery_s() > 0
