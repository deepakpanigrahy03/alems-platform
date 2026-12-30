"""B29: session level trust laws are evaluated once per session and named as such."""
from core.validation import thermal_laws as tl

SESSION_LAWS = ('recorder_gaps', 'sample_rate', 'clock_mapping', 'clock_step', 'spans_tile_session', 'run_slots_matched', 'recording_covers_gaps', 'cooldown_reached', 'no_external_gpu_activity', 'desktop_graphics_on_gpu')


def test_session_scope_and_one_row_per_session():
    cat = tl.load_catalog()
    laws = {l["id"]: l for l in cat["laws"]}
    for lid in SESSION_LAWS:
        assert laws[lid]["scope"] == "session", lid
        assert "SELECT rss.session_id" in laws[lid]["sql"] and "GROUP BY rss.session_id" in laws[lid]["sql"], lid


def test_handover_level_and_split_spans():
    import heatspan
    cat = tl.load_catalog()
    assert tl.levels(cat)["handover_gap_ms"] == heatspan.DEFAULT.gap_split_s * 1000.0   # shared, never typed
    assert "VLLM::EngineCor" in tl.levels(cat)["sut_process_names"]
    laws = {l["id"]: l for l in cat["laws"]}
    assert "spans_run_match" not in laws["spans_tile_session"]["sql"]
    assert "spans_run_match" in laws["run_slots_matched"]["sql"]
    assert "gpu_process_samples" in laws["no_external_gpu_activity"]["sql"]
    assert "graphics" in laws["desktop_graphics_on_gpu"]["sql"]


def test_goal_trust_keeps_session_laws(capsys):
    from core.cli import show_thermal as st
    run_law = {"id": "peak_below_stop", "scope": "run"}
    ses_law = {"id": "recorder_gaps", "scope": "session"}
    results = [(run_law, [(3647, 60.0, 92.0, tl.HOLD, -32.0), (9999, 1.0, 0.0, tl.FAIL, 1.0)], None),
               (ses_law, [(497, -192.0, 0.0, tl.HOLD, -192.0)], None)]
    st._goal_trust(results, {3647})
    out = capsys.readouterr().out
    assert "peak_below_stop" in out and "hold 1" in out and "fail" not in out
    assert "recorder_gaps" in out
    st._goal_trust(results, {3647}, session=498)
    assert "recorder_gaps" not in capsys.readouterr().out


def test_worst_note_names_the_session():
    law = {"id": "x", "unit": "ms", "scope": "session", "op": "<=", "tolerance": 0}
    note = tl.summary(law, [(497, 3000.0, 0.0, tl.FAIL, 3000.0)])[4]
    assert note.startswith("session 497")
    law["scope"] = "run"
    assert tl.summary(law, [(3647, 1.0, 0.0, tl.FAIL, 1.0)])[4].startswith("run 3647")
