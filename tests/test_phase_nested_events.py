"""Nested events (tool_call inside execution) count once in phase totals and coverage."""
from core.attribution.legacy_v1.phase_attribution_etl import _top_level_ids


def _ev(eid, s, e):
    return {"event_id": eid, "start_time_ns": s, "end_time_ns": e}


def test_tool_call_inside_execution_is_nested():
    # run 6 shape: execution 27.52 ms contains tool_call 27.44 ms
    evs = [_ev(1, 0, 37), _ev(2, 100, 27_519_844), _ev(3, 125, 27_437_693), _ev(4, 27_530_000, 8_370_000_000)]
    assert _top_level_ids(evs) == {1, 2, 4}


def test_disjoint_events_all_top_level():
    evs = [_ev(1, 0, 10), _ev(2, 10, 20), _ev(3, 25, 30)]
    assert _top_level_ids(evs) == {1, 2, 3}


def test_identical_windows_both_kept():
    evs = [_ev(1, 0, 10), _ev(2, 0, 10)]
    assert _top_level_ids(evs) == {1, 2}
