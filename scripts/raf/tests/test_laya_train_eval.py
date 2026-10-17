"""
Tests for laya_train.py (pure parts) and laya_eval.py. No GPU, no laya.

Run: pytest scripts/raf/tests/test_laya_train_eval.py -q
"""

import json
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import laya_eval as ev  # noqa: E402
import laya_train as lt  # noqa: E402


def test_split_never_shares_a_task():
    tasks = ["t%d" % i for i in range(20)]
    a = lt.split_tasks(tasks, None, 0.25, 0.25, seed=0)
    assert set(a) == set(tasks)
    assert {v for v in a.values()} == {"train", "calib", "test"}
    assert lt.split_tasks(tasks, None, 0.25, 0.25, seed=0) == a  # seeded


def test_split_uses_given_test_tasks():
    a = lt.split_tasks(["a", "b", "c", "d", "e"], ["b", "d"], 0.25, 0.25, seed=1)
    assert [t for t, s in a.items() if s == "test"] == ["b", "d"]


def test_laya_row_boolean_label():
    row = lt.laya_row({"text": "x", "label": 0}, "ear_recovery_success")
    assert row["expected"]["ear_recovery_success"] is False
    assert row["questions"]["ear_recovery_success"]["type"] == "noul"


def test_temperature_recovers_overconfidence():
    rng = random.Random(0)
    true = [rng.random() for _ in range(4000)]
    ys = [int(rng.random() < p) for p in true]
    overconf = [lt.scaled(p, 1 / 2.5) for p in true]  # logits made 2.5x too large
    t = lt.fit_temperature(overconf, ys)
    assert 2.0 < t < 3.1
    assert lt.nll(overconf, ys, t) < lt.nll(overconf, ys, 1.0)


def test_metrics_basic():
    p, y = [0.9, 0.8, 0.2, 0.1], [1, 1, 0, 0]
    assert ev.accuracy(p, y) == 1.0
    assert ev.auroc(p, y) == 1.0
    assert abs(ev.brier(p, y) - 0.025) < 1e-9
    assert ev.auroc([0.5, 0.5], [1, 1]) is None


def test_ece_perfect_and_bad():
    assert ev.ece([0.25] * 4, [1, 0, 0, 0]) < 1e-9
    assert abs(ev.ece([0.95] * 4, [0, 0, 0, 0]) - 0.95) < 1e-9


def test_beta_backoff_and_prior():
    fit = [{"cls": "a", "depth": "SR", "cache": "warm", "label": 1}] * 3
    c = ev.fit_beta(fit)
    assert ev.beta_p({"cls": "a", "depth": "SR", "cache": "warm"}, c) == 4 / 5
    assert ev.beta_p({"cls": "z", "depth": "SR", "cache": "warm"}, c) == 4 / 5  # option level
    assert ev.beta_p({"cls": "z", "depth": "FR", "cache": "cold"}, c) == 4 / 5  # global


def test_evaluate_claim_gate_and_subsets():
    rows = []
    for i in range(40):
        rows.append({"task": "k%d" % (i % 8), "split": "test", "label": i % 2,
                     "cls": "a", "depth": "SR", "cache": "warm", "is_resume": i < 20,
                     "laya_cal": 0.6 if i % 2 else 0.4, "laya_raw": 0.5, "laya_base": None})
    rows.append({"task": "x", "split": "train", "label": 1, "cls": "a", "depth": "SR",
                 "cache": "warm", "is_resume": True})
    res = ev.evaluate(rows, seed=0)
    assert res["n_test_failures"] == 20 and res["claim_allowed"] is False
    assert res["subsets"]["resume"]["n"] == 20
    assert "laya_base" not in res["subsets"]["all"]["methods"]  # missing is skipped
    assert res["subsets"]["all"]["methods"]["laya_cal"]["point"]["accuracy"] == 1.0


def test_contaminating_gate_and_classes():
    import random as _r
    rng = _r.Random(1)
    rows = []
    for i in range(240):
        cls = ["wrong_model_step", "timeout"][i % 2]
        y = int(rng.random() < 0.5)
        good = 0.9 if y else 0.1  # Laya informative on wrong_model_step only
        rows.append({"task": "k%d" % (i % 12), "split": "test", "label": y, "cls": cls,
                     "depth": "SR", "cache": "warm", "is_resume": True,
                     "laya_cal": good if cls == "wrong_model_step" else 0.5,
                     "laya_raw": 0.5, "laya_base": None, "beta": 0.5})
    res = ev.evaluate(rows, seed=0, oof=True)
    assert "class:wrong_model_step" in res["subsets"] and "class:timeout" in res["subsets"]
    assert res["subsets"]["contaminating"]["n"] == 120
    assert res["laya_better_on_contaminating"] is True
    assert res["subsets"]["class:timeout"]["laya_cal_minus_beta_brier"]["a_better"] is False
