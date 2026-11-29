"""
Attribution v4: one rule for every window. Answers worked out by hand
(SPEC_attributed_energy_one_rule.md and its review).
Author: Deepak Panigrahy. Date: 2026-11-28. Version: 1.0.0
"""
from core.attribution import attributed_energy as AE

J = 1_000_000
MS = 1_000_000


def _v(c, a, b):
    return AE.window_energy(c, a * MS, b * MS)


# Two 100 ms readings of 10 J and 20 J, baseline 50 W (5 J per reading), shares 0.5 and 0.25
E2 = [(0, 100 * MS, 10 * J), (100 * MS, 200 * MS, 20 * J)]
T2 = [(0, 100 * MS, 1, 2), (100 * MS, 200 * MS, 1, 4)]
C2 = AE.contributions(E2, T2, 50.0, None)


def test_whole_task():
    assert abs(_v(C2, 0, 200)["value"] - 6.25 * J) < 1e-6


def test_phases_split_inside_a_reading_add_up():
    a, b = _v(C2, 0, 150)["value"], _v(C2, 150, 200)["value"]
    assert abs(a - 4.375 * J) < 1e-6 and abs(b - 1.875 * J) < 1e-6
    assert abs(a + b - 6.25 * J) < 1e-6


def test_short_phase_inside_one_reading_is_not_zero():
    assert abs(_v(C2, 120, 140)["value"] - 0.75 * J) < 1e-6


def test_short_phase_across_two_readings():
    assert abs(_v(C2, 90, 110)["value"] - 0.625 * J) < 1e-6


def test_below_idle_stays_signed():
    c = AE.contributions([(0, 100 * MS, 4 * J)], [(0, 100 * MS, 1, 2)], 50.0, None)
    assert abs(_v(c, 0, 100)["value"] + 0.5 * J) < 1e-6


def test_missing_ticks_use_the_run_share_and_say_so():
    c = AE.contributions(E2, T2[:1], 50.0, 0.25)
    r = _v(c, 0, 200)
    assert abs(r["value"] - 6.25 * J) < 1e-6 and r["inferred_ns"] == 100 * MS


def test_collector_timestamp_is_the_interval_end():
    assert AE.reading_interval(100 * MS, 100 * MS) == (0, 100 * MS)


def test_both_partial_edges_plus_a_whole_reading():
    e3 = [(0, 100 * MS, 10 * J), (100 * MS, 200 * MS, 10 * J), (200 * MS, 300 * MS, 10 * J)]
    c = AE.contributions(e3, [(0, 300 * MS, 3, 3)], 0.0, None)
    r = _v(c, 50, 250)
    assert abs(r["value"] - 20 * J) < 1e-6 and r["edge_readings"] == 2


def test_zero_process_ticks_is_measured_zero():
    c = AE.contributions(E2, [(0, 100 * MS, 1, 2), (100 * MS, 200 * MS, 0, 4)], 50.0, None)
    assert abs(_v(c, 0, 200)["value"] - 2.5 * J) < 1e-6


def test_missing_ticks_without_run_share_is_unknown():
    c = AE.contributions(E2, T2[:1], 50.0, None)
    assert _v(c, 0, 200)["value"] is None


def test_window_without_readings_is_unknown_not_zero():
    assert _v(C2, 200, 250)["value"] is None
    assert _v(C2, 50, 50)["value"] == 0          # zero length window


def test_counter_wrap_is_not_used():
    c = AE.contributions([(0, 100 * MS, -5)], [(0, 100 * MS, 1, 2)], 0.0, None)
    assert c == []


def test_any_partition_adds_to_the_whole():
    parts = [_v(C2, a, b)["value"] for a, b in [(0, 37), (37, 151), (151, 200)]]
    assert abs(sum(parts) - 6.25 * J) < 1e-6


def test_round_closed_splits_one_microjoule_exactly():
    whole, ints = AE.round_closed([0.5, 0.5])
    assert whole == 1 and sum(ints) == 1


def test_round_closed_signed_and_many_parts():
    parts = [1.4, -0.3, 2.45, 0.45, 3.0001]
    whole, ints = AE.round_closed(parts)
    assert sum(ints) == whole == 7 and all(abs(i - p) < 1 for i, p in zip(ints, parts))


def test_phase_etl_uses_the_one_rule():
    import inspect
    from core.attribution.legacy_v1 import phase_attribution_etl as P
    src = inspect.getsource(P.compute_phase_attribution) + inspect.getsource(P._compute_v4)
    assert "AE.round_closed" in src and "AE.window_energy" in src
