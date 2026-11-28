"""Only the Laya arm declares that it calls a model."""
from alems_plugin_bfcl.decider.adapter import ctrl_beta, ctrl_laya


def test_flags():
    assert ctrl_laya.uses_model is True
    assert ctrl_beta.uses_model is False
