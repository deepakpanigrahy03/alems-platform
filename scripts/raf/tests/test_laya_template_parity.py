"""
Parity: the plugin renders the same text the export produced for training.

Run from the repo root: pytest scripts/raf/tests/test_laya_template_parity.py -q
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / "alems-plugin-laya"))
import laya_export as le  # noqa: E402
from alems_plugin_laya.template import render  # noqa: E402

LONG = "x" * 3000 + "END"


def export_text(error, user, agent, depth="SR", cache="warm"):
    fields = {"error": error, "last_user": user, "last_agent": agent}
    meta = {"cls": "tool_error", "point": "early", "depth": depth, "cache": cache, "attempt": 2}
    return le.render("ear_recovery_success", meta, fields, le.Budget(None))[0]


def test_same_text_short_and_long():
    for err, user, agent in [("e: boom", "do it", "call a({})"), (LONG, LONG, LONG),
                             ("none", "none", "none")]:
        state = {"cls": "tool_error", "point": "early", "attempt": 2,
                 "error": err, "last_user": user, "last_agent": agent}
        assert render("ear_recovery_success", state, "SR_warm") == export_text(err, user, agent)
