"""Spec 46.12 part 2: calibrate_gate step validation."""
import pytest

import core.campaign.campaign_file as cf


def test_defaults_and_override():
    s = cf._check_calibrate(0, "01-calibrate_gate", {"settle_s": 60})
    assert s["kind"] == "calibrate_gate" and s["settle_s"] == 60 and s["measure_s"] == 600


def test_rejects_unknown_and_negative():
    with pytest.raises(cf.CampaignFileError):
        cf._check_calibrate(0, "x", {"bogus": 1})
    with pytest.raises(cf.CampaignFileError):
        cf._check_calibrate(0, "x", {"measure_s": -5})


def test_step_kind_registered():
    assert "calibrate_gate" in cf.STEP_KINDS
