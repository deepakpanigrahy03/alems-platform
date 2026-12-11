"""Spec 46.12 §3.7: --dry-run checks and --start-at."""
import pytest

import core.cli.cmd_campaign as cc


def _cfg(n=3):
    steps = [{"step_id": "%02d-wait" % (i + 1), "kind": "wait", "seconds": 1} for i in range(n)]
    return {"steps": steps, "settings": {"guard": "none"}}


def test_start_at_drops_earlier_steps():
    cfg = _cfg()
    assert cc._apply_start_at(cfg, 2) == ["01-wait"]
    assert [s["step_id"] for s in cfg["steps"]] == ["02-wait", "03-wait"]
    assert cc._apply_start_at(_cfg(), None) == []
    with pytest.raises(SystemExit):
        cc._apply_start_at(_cfg(), 9)


def test_dry_run_flags_generic_platform(monkeypatch):
    monkeypatch.setattr(cc, "_heatguard_levels", lambda: {"platform": "generic", "start_cap_c": None})
    import core.campaign.watchdog_client as wc
    monkeypatch.setattr(wc.HeatguardClient, "available", lambda self: True)
    ok, line = cc._dry_guard({"settings": {}})[0]
    assert not ok and "platform package" in line


def test_dry_run_starts_nothing(monkeypatch):
    seen = []
    monkeypatch.setattr(cc, "_log", lambda m: seen.append(m))
    assert cc._dry_run(_cfg(2)) == 0
    assert any("nothing started" in m for m in seen)
