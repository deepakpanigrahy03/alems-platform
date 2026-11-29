"""The EAR decision core has one implementation: BFCL's decider modules share the library's objects."""
from alems_plugin_bfcl.decider import base, beta_p, predict
from alems_ear._vendor import base as L_base, beta_p as L_beta_p, predict as L_predict


def test_same_objects_not_copies():
    assert base.FailureState is L_base.FailureState and base.OPTIONS is L_base.OPTIONS
    assert beta_p.BetaP is L_beta_p.BetaP
    assert all(getattr(predict, k) is v for k, v in vars(L_predict).items()
               if not k.startswith("__") and callable(v))


def test_names_used_elsewhere_in_bfcl_exist():
    assert callable(base.observable_class)         # react.py
    from alems_plugin_bfcl.decider import ear, token_rule   # the deciders still import
    assert callable(token_rule.token_rule) and ear.Ear
