"""Tests for laya_goals_from_ledgers.py. Run: pytest scripts/raf/tests -q"""

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import laya_goals_from_ledgers as g  # noqa: E402


def row(gid, item, policy, cls="timeout", validity=None, point="early"):
    return {"goal_id": gid, "item_id": item, "validity": validity or [],
            "plan": {"task": "bfcl_t1", "cls": cls, "point": point, "policy": policy}}


def test_rules(tmp_path):
    rows = [row(10, "a", "SR_warm"), row(20, "a", "SR_warm"),       # rerun replaces 10
            row(11, "a", "FR_warm"),
            row(12, "b", "SR_warm", validity=["idle"]),              # invalid
            row(13, "c", "B0", cls="none", point=None)]              # no failure
    led = tmp_path / "l.jsonl"
    led.write_text("\n".join(json.dumps(r) for r in rows))
    out = tmp_path / "g.csv"
    g.main(["--ledger", str(led), "--source", "e1", "--out", str(out)])
    got = list(csv.DictReader(open(out)))
    assert [int(r["goal_id"]) for r in got] == [11, 20]
    assert got[0]["source"] == "e1" and got[1]["task"] == "bfcl_t1"


def test_counts():
    goals, stats = g.select([row(1, "a", "SR_warm"), row(2, "a", "SR_warm"),
                             row(3, "b", "SR_warm", validity=["x"])], "e1b")
    assert stats == {"ledger_rows": 3, "superseded": 1, "invalid": 1, "kept": 1}
