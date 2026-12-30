"""Z and V (baseline free exposure) reproduce HeatSpan at any baseline (master reply to ASK 46.19)."""
from dataclasses import replace

import numpy as np
import pytest

heatspan = pytest.importorskip("heatspan")


def _trace():
        """A 10 minute synthetic trace with fast swings and one 10 s gap."""
        t = np.concatenate([np.arange(0, 300, 0.1), np.arange(310, 600, 0.1)])
        y = 50 + 25 * np.sin(t / 40) ** 2 + 3 * np.sin(t)
        return heatspan.from_zones(t, y, [1] * len(t), replace(heatspan.DEFAULT, baseline_c=49.3), origin="none")


def test_zv_reproduces_exposure_at_third_baseline():
        """X(41.8) from Z and V equals HeatSpan run at 41.8 C, for the session and every window."""
        from core.validation import thermal_account as ta
        tr = _trace()
        ws = [heatspan.Window("g1", 10, 200, "goal", True), heatspan.Window("g2", 250, 500, "goal", False)]
        pairs = ta.zv(tr, ws, (0.0, 600.0), ("goal", "idle", "other"), 49.3)
        third = heatspan.account(replace(tr, params=replace(tr.params, baseline_c=41.8)), ws, session=(0.0, 600.0),
                                 view=("goal", "idle", "other"))
        want = {"session": third.exposure, **{w.id: w.exposure for w in third.windows}}
        for key, x in want.items():
                got = ta.exposure_at(pairs[key], 41.8, tr.params)
                assert abs(got - x) <= 1e-9 * max(1.0, abs(x)), key


def test_yaml_baselines_by_machine_and_era():
        """The yaml holds GB10 cleaned 49.8 C (B28) and a null dusty era, split at 2026-11-30 11:15 UTC."""
        from core.validation import thermal_account as ta
        cfg, digest = ta._laws_yaml()
        rows = {(b["machine"], b["era"]): b for b in cfg["baselines"]}
        assert rows[("gb10", "cleaned")]["value_c"] == 49.8
        assert rows[("gb10", "dusty")]["value_c"] is None
        assert ta._utc_ns("2026-11-30T11:15:00Z") == 1796037300 * 10 ** 9
        assert len(digest) == 12
