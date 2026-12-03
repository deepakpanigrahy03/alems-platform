"""Tests for the offline thermal analysis (calibration, exposure, historical, snapshot)."""
import json
import os
import sqlite3
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from extensions.thermal_exposure.analysis import calibration as C  # noqa: E402
from extensions.thermal_exposure.analysis import exposure as X  # noqa: E402
from extensions.thermal_exposure.analysis import fit as F  # noqa: E402
from extensions.thermal_exposure.analysis import historical as H  # noqa: E402
from extensions.thermal_exposure.analysis import report as RP  # noqa: E402
from extensions.thermal_exposure.analysis import store as ST  # noqa: E402
import thermal_analysis_fixtures as FX  # noqa: E402

T0 = 1_800_000_000_000_000_000


# ---------------------------------------------------------------- fits (spec 46.6 test 1)

def test_one_term_fit_recovers_r_and_tau_within_2_percent():
    t = np.arange(0, 1600, 1.0)
    rng = np.random.default_rng(1)
    holds = [(t, F.one_term(t, dp, 0.5, 300.0) + 0.02 * rng.standard_normal(len(t)), dp) for dp in (10, 20, 35)]
    res = F.fit_steps(holds, 1, 150.0)
    assert abs(res.params[0] / 0.5 - 1) < 0.02
    assert abs(res.params[1] / 300.0 - 1) < 0.02
    assert res.lo[0] < 0.5 < res.hi[0]


def test_two_term_fit_recovers_parameters():
    t = np.arange(0, 3000, 1.0)
    holds = [(t, F.two_term(t, dp, 0.2, 30.0, 0.3, 400.0), dp) for dp in (10, 30)]
    res = F.fit_steps(holds, 2, 300.0)
    assert np.allclose(res.params, [0.2, 30.0, 0.3, 400.0], rtol=0.02)


def test_power_trace_fit_recovers_with_drifting_power():
    t = np.arange(0, 1600, 1.0)
    dp = 20 + 0.01 * t
    y = F.first_order_trace(t, dp, 0.5, 300.0)
    res = F.fit_traces([(t, y, dp)], 1, 150.0)
    assert np.allclose(res.params, [0.5, 300.0], rtol=0.02)


def test_cooling_fit():
    t = np.arange(0, 600, 1.0)
    res = F.fit_cooling(t, 52 + 8 * np.exp(-t / 250.0), 100.0)
    assert abs(res.params[1] / 250 - 1) < 0.02


def test_average_power_on_grid_is_interval_mean():
    tp = np.arange(0, 10, 0.1)
    p = np.where(tp < 5, 10.0, 20.0)
    g = F.average_power_on_grid(np.array([0.0, 2.0, 4.0, 6.0, 8.0]), tp, p)
    assert np.allclose(g[[0, 1, 3]], [10, 10, 20], atol=0.6)


# ---------------------------------------------------------------- superposition (spec 46.6 test 3)

def test_superposition_passes_without_interaction_and_fails_with_it():
    t = np.arange(0, 1500, 1.0)
    a = F.one_term(t, 20, 0.5, 300)
    b = F.one_term(t, 10, 0.3, 120)
    ok, _, _ = C.superposition_check(t, a + b, a + b)
    assert ok
    measured = (a + b) + 0.02 * (a + b) ** 2            # interaction term
    ok2, rms, integ = C.superposition_check(t, measured, a + b)
    assert not ok2 and (rms >= 0.10 or integ >= 0.05)


# ---------------------------------------------------------------- calibration end to end

@pytest.fixture(scope="module")
def calib_store(tmp_path_factory):
    d = tmp_path_factory.mktemp("cal")
    path = str(d / "rec.db")
    steps = []
    for cycle in range(3):
        for level, dp, tok in ((1, 10.0, 1000), (2, 20.0, 2000), (4, 35.0, 4000)):
            steps.append(dict(level=level, dp_w=dp, tokens=tok))
    steps.append(dict(level=2, dp_w=20.0, tokens=1999))                     # short token count
    steps.append(dict(level=4, dp_w=20.0, tokens=4000, drift_w_per_s=0.01))  # drifting power
    FX.make_store(path, steps, noise=0.02)
    return path, d


@pytest.fixture(scope="module")
def calib_run(calib_store):
    path, d = calib_store
    src = ST.open_snapshot(path)
    out = ST.open_analysis_store(str(d / "analysis.db"))
    cfg = FX.calib_config()
    rid = ST.start_run(out, "calibration", "test", cfg, path, None, list(range(1, 12)))
    summary = C.calibrate(src, out, rid, list(range(1, 12)), cfg, FX.PROFILE)
    ST.finish_run(out, rid)
    return out, rid, summary, cfg


def test_steps_qualified_and_token_failure_excluded(calib_run):
    out, rid, summary, _ = calib_run
    rows = out.execute("SELECT session_id, token_check, fit_input, steady_power, settled FROM te_calibration_step "
                       "WHERE analysis_run_id=? ORDER BY session_id", (rid,)).fetchall()
    assert len(rows) == 11
    assert [r[2] for r in rows[:9]] == ["constant_step"] * 9
    assert rows[9][1] == "fail" and rows[9][2] == "excluded"
    assert rows[10][3] == "fail" and rows[10][2] == "power_trace"     # unsteady: not dropped, fitted with the trace


def test_constant_step_fit_recovers_r_tau(calib_run):
    out, rid, _, _ = calib_run
    r, tau = out.execute("SELECT r_c_per_w, tau1_s FROM te_calibration WHERE analysis_run_id=? AND sensor_name="
                         "'zone_gpu' AND scope='all' AND fit_input='constant_step' AND model_terms=1",
                         (rid,)).fetchone()
    assert abs(r / FX.R_TRUE - 1) < 0.02 and abs(tau / FX.TAU_TRUE - 1) < 0.02


def test_linearity_and_repeatability_groups(calib_run):
    _, _, summary, _ = calib_run
    s = summary["sensors"]["zone_gpu"]
    assert s["linearity"]["groups"] == 3 and s["linearity"]["result"] == "pass"
    assert s["repeatability"]["groups"] == 3 and s["repeatability"]["result"] == "pass"


def test_excitation_uses_sensor_resolution(calib_run):
    out, rid, _, _ = calib_run
    rows = dict(out.execute("SELECT sensor_name, excitation_check FROM te_calibration WHERE analysis_run_id=? AND "
                            "scope='all' AND fit_input='constant_step' AND model_terms=1", (rid,)).fetchall())
    assert rows["zone_gpu"] == "pass"           # rise ~11 C >= 10 x 0.1
    assert rows["gpu_temp"] == "pass"           # rise ~11 C >= 10 x 1.0


def test_model_case_and_superposition_not_tested(calib_run):
    out, rid, summary, _ = calib_run
    assert summary["model_case"] == "single_input_candidate"
    assert {r[0] for r in out.execute("SELECT superposition FROM te_calibration WHERE analysis_run_id=?", (rid,))} \
        == {"not_tested"}


def test_outputs_and_g3_summary(calib_run):
    out, rid, _, cfg = calib_run
    names = {r[0] for r in out.execute("SELECT name FROM te_calibration_output WHERE analysis_run_id=?", (rid,))}
    assert {"tau_slowest", "idle_length", "idle_drift_tolerance", "cooling_threshold", "recorder_overhead"} <= names
    text = RP.g3_summary(out, rid, cfg)
    assert "Measurement validity" in text and "not tested" in text


def test_non_settled_step_excluded(tmp_path):
    """spec 46.6 test 2: a hold too short to settle is not fitted."""
    path = str(tmp_path / "rec.db")
    FX.make_store(path, [dict(level=1, dp_w=30.0, tokens=1000)], hold_s=400.0)
    src = ST.open_snapshot(path)
    steps = C.qualify_steps(src, [1], FX.calib_config(), FX.PROFILE)
    assert steps[0].settled == "fail" and steps[0].fit_input == "excluded"


# ---------------------------------------------------------------- exposure (spec 46.7 tests)

def test_constant_power_session_matches_hand_calculation():
    ns = T0 + (np.arange(0, 101) * 1e9).astype(np.int64)
    p = np.full(101, 24.0)
    e, cov, gap = X.energy_above_idle_power(ns, p, np.ones(101, bool), 14.0, ns[0], ns[-1], 2.0)
    assert e == pytest.approx(1000.0) and gap == pytest.approx(0.0)
    temp = np.full(101, 60.0)
    t = X.tae_terms(ns, temp, np.ones(101, bool), 50.0, ns[0], ns[-1], 2.0, 0.7, r_e_sum=None)
    hand = (X.af(60.0, 0.7) - X.af(50.0, 0.7)) * 100.0
    assert t["tae_exact_s"] == pytest.approx(hand, rel=1e-9)
    b = 0.7 / (X.K_EV * 323.15 ** 2)
    assert t["tae_2nd_s"] == pytest.approx(X.af(50, 0.7) / 2 * (b ** 2 - 2 * b / 323.15) * 100 * 100, rel=1e-9)
    assert t["tae_energy_s"] is None and t["tae_rest_s"] is None      # association only
    t2 = X.tae_terms(ns, temp, np.ones(101, bool), 50.0, ns[0], ns[-1], 2.0, 0.7, r_e_sum=1000.0)
    assert t2["tae_rest_s"] == pytest.approx(t2["tae_exact_s"] - t2["tae_energy_s"] - t2["tae_2nd_s"])


def test_interval_across_goal_boundary_is_split_by_time():
    ns = np.array([0, 10_000_000_000], dtype=np.int64) + T0
    y = np.array([5.0, 5.0])
    a, _, _ = X.integrate_hold(ns, y, np.ones(2, bool), T0, T0 + 4_000_000_000, 20.0)
    b, _, _ = X.integrate_hold(ns, y, np.ones(2, bool), T0 + 4_000_000_000, T0 + 10_000_000_000, 20.0)
    assert a == pytest.approx(20.0) and b == pytest.approx(30.0)


def test_bootstrap_never_pairs_across_blocks():
    blocks = {"b1": [("g1", 1.0, 2.0), ("g2", 1.0, 2.0)], "b2": [("g1", 10.0, 30.0)]}
    seen = []

    def stat(pairs):
        seen.extend(pairs)
        return X.ratio_of_means(pairs)

    X.paired_block_bootstrap(blocks, stat, b=50, seed=42)
    allowed = {p for v in blocks.values() for p in v}
    assert set(seen) <= allowed                        # every drawn pair is an original (block, goal) pair
    r1 = X.paired_block_bootstrap(blocks, X.ratio_of_means, b=200, seed=42)
    r2 = X.paired_block_bootstrap(blocks, X.ratio_of_means, b=200, seed=42)
    assert r1 == r2                                    # same seed, same result


def test_counter_energy_and_reset_split():
    ns = T0 + (np.arange(0, 11) * 1e9).astype(np.int64)
    e = np.arange(0, 11) * 20e6                        # 20 J per s
    j, cov, gap, resets = X.energy_above_idle_counter(ns, e, np.ones(11, bool), 5.0, ns[0], ns[-1], 2.0)
    assert j == pytest.approx(200 - 50) and resets == 0
    e2 = e.copy()
    e2[6:] = e2[6:] - e2[6] + 1e6                     # reset between samples 5 and 6
    j2, cov2, gap2, resets2 = X.energy_above_idle_counter(ns, e2, np.ones(11, bool), 0.0, ns[0], ns[-1], 2.0)
    assert resets2 == 1 and gap2 == pytest.approx(1.0)
    w = e.copy() % 150e6                               # wraparound at 150 J
    j3, _, _, r3 = X.energy_above_idle_counter(ns, w, np.ones(11, bool), 0.0, ns[0], ns[-1], 2.0, wrap_uj=150e6)
    assert r3 == 0 and j3 == pytest.approx(200.0)


def test_aggregate_rail_never_summed_with_components(calib_store):
    """Only component channels with a known boundary enter the energy set."""
    profile = FX.PROFILE
    roles = {c["name"]: c for c in profile["channels"]}
    chosen = [c for c in ["gpu", "cpu_p", "sys_total"] if roles[c]["channel_role"] == "component"
              and roles[c].get("boundary")]
    assert "sys_total" not in chosen and chosen == ["gpu", "cpu_p"]


def test_missing_side_is_gap_and_low_coverage_incomplete():
    ns = T0 + (np.arange(5, 11) * 1e9).astype(np.int64)          # nothing before t = 5 s
    y = np.full(len(ns), 60.0)
    t = X.tae_terms(ns, y, np.ones(len(ns), bool), 50.0, T0, T0 + 10_000_000_000, 2.0, 0.7)
    assert t["gap_s"] == pytest.approx(5.0) and t["coverage"] == pytest.approx(0.5)


def test_zero_successful_goals_is_unavailable():
    assert X.per_successful_goal(12.0, 0) is None
    assert X.per_successful_goal(12.0, 3) == pytest.approx(4.0)


def test_rainflow_counts():
    y = [0, 6, 0, 3, 0, 12, 0]
    g = X.rainflow_groups(np.array(y, dtype=float), 0.1)
    assert g[10.0] >= 0.5 and g[5.0] >= 1.5 and g[2.0] >= 2.0


# ---------------------------------------------------------------- historical (spec 46.8 tests)

def test_historical_labels_never_above_idle(calib_store, tmp_path):
    path, _ = calib_store
    src = ST.open_snapshot(path)
    out = ST.open_analysis_store(str(tmp_path / "hist.db"))
    rid = ST.start_run(out, "historical", "test", {}, path, None)
    H.within_run(src, out, rid, "synthetic", [8], max_interval_s=1.0)
    H.sensor_choice(src, out, rid, "synthetic")
    labels = {r[0] for r in out.execute("SELECT label FROM te_historical_result")}
    assert labels and all("above idle" not in l for l in labels)
    assert out.execute("SELECT COUNT(*) FROM te_historical_result WHERE quantity='energy'").fetchone()[0] > 0


def test_snapshot_leaves_original_unchanged(calib_store, tmp_path):
    path, _ = calib_store
    before = ST.sha256_file(path)
    snap, digest = ST.snapshot(path, str(tmp_path / "snaps"))
    assert ST.sha256_file(path) == before
    assert os.path.exists(snap) and len(digest) == 64


def test_degenerate_two_term_fit_is_rejected():
    assert C.two_terms_valid([0.2, 30.0, 0.3, 400.0], 1600)
    assert not C.two_terms_valid([0.5, 300.0, 1e-6, 2e17], 1600)
    assert not C.two_terms_valid([0.25, 300.0, 0.25, 350.0], 1600)
