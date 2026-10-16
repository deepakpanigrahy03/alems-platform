"""Tests for laya_score_test.py (guards and output). No GPU. Run: pytest scripts/raf/tests -q"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import laya_score_test as st  # noqa: E402
import laya_train as lt  # noqa: E402


def rec(task, label, tv="v2", ev="1.1.0"):
    return {"decision": "ear_recovery_success", "task": task, "text": "x", "label": label,
            "template_version": tv, "export_version": ev, "cls": "a", "depth": "SR",
            "cache": "warm", "is_resume": True, "example_id": task + str(label)}


def setup(tmp_path, dev, test, held, tv="v2"):
    model = tmp_path / "model"
    model.mkdir(parents=True)
    (model / "laya_r7_meta.json").write_text(json.dumps(
        {"template_version": tv, "export_version": "1.1.0", "temperature": 2.0, "data_sha": "x"}))
    for name, rows in (("dev.jsonl", dev), ("test.jsonl", test)):
        (tmp_path / name).write_text("\n".join(json.dumps(r) for r in rows))
    (tmp_path / "held.txt").write_text("\n".join(held))
    return ["--model", str(model), "--dev-data", str(tmp_path / "dev.jsonl"),
            "--test-data", str(tmp_path / "test.jsonl"), "--test-tasks", str(tmp_path / "held.txt"),
            "--out", str(tmp_path / "out")]


def test_scores_test_and_marks_splits(tmp_path, monkeypatch):
    monkeypatch.setattr(lt, "predict", lambda m, recs, d, b: [0.9 for _ in recs])
    args = setup(tmp_path, [rec("bfcl_d1", 1)], [rec("bfcl_h1", 0), rec("bfcl_h1", 1)], ["h1"])
    assert st.main(args) == 0
    rows = [json.loads(l) for l in open(tmp_path / "out" / "predictions.jsonl")]
    test = [r for r in rows if r["split"] == "test"]
    assert len(test) == 2 and abs(test[0]["laya_cal"] - lt.scaled(0.9, 2.0)) < 1e-9
    assert [r["split"] for r in rows if r["task"] == "bfcl_d1"] == ["train"]


def test_refuses_version_mismatch(tmp_path):
    args = setup(tmp_path, [rec("d1", 1)], [rec("h1", 1)], ["h1"], tv="v1")
    with pytest.raises(SystemExit, match="version mismatch"):
        st.main(args)


def test_refuses_leak_and_stray(tmp_path):
    with pytest.raises(SystemExit, match="development data holds"):
        st.main(setup(tmp_path / "a", [rec("h1", 1)], [rec("h1", 1)], ["h1"]))
    with pytest.raises(SystemExit, match="outside the held out"):
        st.main(setup(tmp_path / "b", [rec("d1", 1)], [rec("x9", 1)], ["h1"]))
