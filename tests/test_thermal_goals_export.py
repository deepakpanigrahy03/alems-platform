"""goals.csv: one row per goal, completed and verified apart, previous goal context, no private strings."""
import csv
from dataclasses import replace

import numpy as np
import pytest

heatspan = pytest.importorskip("heatspan")


def _acc_info():
        """Two goals on a synthetic trace after the cleaning date; the second is completed but wrong."""
        from core.validation import thermal_account as ta
        t = np.arange(0, 600, 0.1)
        y = 50 + 25 * np.sin(t / 40) ** 2
        tr = heatspan.from_zones(t, y, [1] * len(t), replace(heatspan.DEFAULT, baseline_c=49.3), origin="none")
        ws = [heatspan.Window("goal:1", 10, 200, "goal", success=True, attrs={"task": "a", "completed": True, "attempts": 1}),
              heatspan.Window("goal:2", 250, 500, "goal", success=False, attrs={"task": "b", "completed": True, "attempts": 2})]
        acc = heatspan.account(tr, ws, session=(0.0, 600.0))
        info = {"windows": ws, "zv": ta.zv(tr, ws, (0.0, 600.0), ("goal", "idle", "other"), 49.3),
                "start_ns": ta._utc_ns("2026-12-10T00:00:00Z"), "baseline_c": 49.3,
                "baseline_source": "gb10 cleaned era", "loaded_idle_c": 41.8}
        return ta, acc, info


def test_goal_rows(tmp_path):
        """Rows in time order; verified kept apart from completed; previous goal context; Z and V present."""
        ta, acc, info = _acc_info()
        msg = ta.goals_csv(acc, info, str(tmp_path), 7)
        rows = list(csv.DictReader(open(tmp_path / "goals.csv")))
        assert "2 goals, 1 verified correct" in msg
        assert [r["goal"] for r in rows] == ["1", "2"]
        assert rows[1]["completed"] == "1" and rows[1]["verified"] == "0"
        assert rows[0]["prev_pause_s"] == "" and float(rows[1]["prev_pause_s"]) == 50.0
        assert rows[0]["before_cleaning"] == "0" and float(rows[0]["v_s"]) == pytest.approx(190.0)
        text = (tmp_path / "goals.csv").read_text().lower()
        assert not [b for b in ("/home", "/mnt", "dpani", "gn100-2b96", "alems") if b in text]

def test_unreliable_below_coverage_floor():
        """A window under 0.9 coverage is labelled, never given as a number."""
        from types import SimpleNamespace
        from core.validation import thermal_account as ta
        assert ta.unreliable(SimpleNamespace(coverage=0.34)) == "unreliable (coverage 34%)"
        assert ta.unreliable(SimpleNamespace(coverage=0.95)) is None

def test_session_unreliable_uses_lowest_goal_coverage():
        """A session with any goal under 0.9 coverage shows no total; the label carries the lowest goal coverage."""
        from types import SimpleNamespace as S
        from core.validation import thermal_account as ta
        acc = S(windows=[S(kind="goal", coverage=0.95), S(kind="goal", coverage=0.06), S(kind="attempt", coverage=0.01)])
        assert ta.session_unreliable(acc) == "unreliable (coverage 6%)"
        assert ta.session_unreliable(S(windows=[S(kind="goal", coverage=0.95)])) is None

def test_board_range_and_stop_breached_column():
        """--sessions A-B parses; goals.csv carries stop_breached."""
        from core.cli.show_thermal import _range
        from core.validation import thermal_account as ta
        assert _range("447-520") == (447, 520) and _range("11") == (11, 11)
        assert "stop_breached" in ta.GOAL_COLUMNS
