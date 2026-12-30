"""B28: GB10 baselines by era (old firmware 49.8 C with the E0 median 49.3 C as cross check, new firmware 43.6 C,
dusty era none) and HeatSpan 1.2.1 rules in force."""
import heatspan

from core.validation import thermal_account as ta


def test_gb10_eras():
    cfg, _ = ta._laws_yaml()
    rows = {(b["machine"], b["era"]): b for b in cfg["baselines"]}
    assert rows[("gb10", "cleaned")]["value_c"] == 49.8
    assert rows[("gb10", "cleaned")]["check_e0_median_c"] == 49.3
    assert rows[("gb10", "cleaned")]["rule"] == "store_pre_window_p25"
    assert rows[("gb10", "new_firmware")]["value_c"] == 43.6
    assert rows[("gb10", "dusty")]["value_c"] is None


def test_heatspan_121_rules():
    assert heatspan.__version__ == "1.2.1"
    m = heatspan.METHODS
    assert m["trace"] == "trace.fresh_in_cell_hottest_zone.v2"
    assert m["coverage"] == "coverage.clip.v2" and m["start"] == "signature.start_at_or_before.v2"
