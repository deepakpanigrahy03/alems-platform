"""
Tests for laya_export.py 1.2.0 on a fixture store. No GPU, no network.

A stand in laya_text module with the contract's functions checks the
plumbing: the export must call failure_context, context_json and laya_text,
pass the harness error, and record both hashes. Byte equality with R6's real
module is checked by laya_parity.py on annotated runs.
Run: pytest scripts/raf/tests/test_laya_export.py -q
"""

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import laya_export as le  # noqa: E402

STUB = '''
import json
TEMPLATE_VERSION = "v3"
def failure_context(messages, cls, harness_error):
    err = None
    for m in reversed(messages):
        if m.get("role") == "tool" and "error" in (m.get("content") or ""):
            err, src = m["content"], "context_tool_text"
            break
    else:
        src = "harness_error_message" if harness_error else "none"
        err = harness_error
    return {"schema": "raf.failure_context/1", "cls": cls.replace("persistent_", ""),
            "error": err, "error_source": src, "last_user": None, "last_agent": [],
            "notice_stripped": False}
def context_json(ctx):
    return json.dumps(ctx, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
def laya_text(ctx_json, option, attempt):
    c = json.loads(ctx_json)
    d, _, k = option.rpartition("_")
    return "decision: ear_recovery_success\\nclass: %s | option: %s,%s | attempt: %d\\nerror: %s" % (
        c["cls"], d, k, attempt, c["error"] or "none")
'''


@pytest.fixture
def run(tmp_path):
    lt = tmp_path / "laya_text.py"
    lt.write_text(STUB)
    db = tmp_path / "s.db"
    c = sqlite3.connect(str(db))
    c.executescript("""
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INT, run_id INT,
      attempt_number INT, failure_type TEXT);
    CREATE TABLE output_quality (attempt_id INT, judge_method TEXT, pass_fail INT);
    CREATE TABLE llm_interactions (run_id INT, step_index INT, request_start_ns INT,
      prompt TEXT, error_message TEXT);
    """)
    c.executemany("INSERT INTO goal_attempt VALUES (?,?,?,?,?)", [
        (1, 10, 100, 1, "tool_error"), (2, 10, 101, 2, "tool_error"),
        (3, 11, 110, 1, "timeout"), (4, 11, 111, 2, "timeout"), (5, 12, 120, 2, "timeout")])
    c.executemany("INSERT INTO output_quality VALUES (?,?,?)",
                  [(2, "bfcl_state", 0), (4, "bfcl_state", 1), (4, "other", 0)])
    ctx = [{"role": "user", "content": "go"}, {"role": "tool", "content": '{"error": "brake"}'}]
    c.executemany("INSERT INTO llm_interactions VALUES (?,?,?,?,?)", [
        (101, 1, 1, json.dumps(ctx), None), (110, 1, 1, "x", "injected rate_limit 429"),
        (111, 1, 1, json.dumps([{"role": "user", "content": "go"}]), None),
        (120, 1, 1, json.dumps([]), None)])
    c.commit()
    c.close()
    goals = tmp_path / "g.csv"
    goals.write_text("goal_id,task,cls,point,policy\n10,t1,tool_error,early,SR_warm\n"
                     "11,t2,persistent_timeout,late,FR_cold\n12,t3,timeout,late,SR_cold\n")
    out = tmp_path / "o.jsonl"
    le.main(["--store", str(db), "--goals-csv", str(goals), "--source", "e2",
             "--out", str(out), "--laya-text", str(lt)])
    recs = {r["goal_id"]: r for r in map(json.loads, out.read_text().splitlines())}
    summary = json.loads((tmp_path / "o.jsonl.summary.json").read_text())
    return db, recs, summary


def test_read_only(run):
    db, _, _ = run
    with pytest.raises(sqlite3.OperationalError):
        le.open_ro(str(db)).execute("INSERT INTO output_quality VALUES (1,'x',1)")


def test_labels_and_skips(run):
    _, recs, summary = run
    assert sorted(recs) == [10, 11] and summary["no_label"] == 1
    assert recs[10]["label"] == 0 and recs[11]["label"] == 1  # judge filtered


def test_text_from_contract_functions(run):
    _, recs, _ = run
    assert recs[10]["text"].startswith("decision: ear_recovery_success\nclass: tool_error | option: SR,warm")
    assert recs[11]["error_source"] == "harness_error_message"
    assert "injected rate_limit 429" in recs[11]["text"]
    assert "class: timeout" in recs[11]["text"]  # persistent_ stripped by failure_context


def test_no_point_in_input(run):
    _, recs, _ = run
    for r in recs.values():
        assert "point" not in r["text"] and "early" not in r["text"] and "late" not in r["text"]
        assert "point" not in json.loads(r["ctx_json"])


def test_hashes_and_version(run):
    _, recs, summary = run
    r = recs[10]
    assert r["text_sha256"] == hashlib.sha256(r["text"].encode()).hexdigest()
    assert r["ctx_sha256"] == hashlib.sha256(r["ctx_json"].encode()).hexdigest()
    assert r["template_version"] == "v3" == summary["template_version"]
    assert summary["export_version"] == "1.2.0"


def test_missing_function_refuses(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("TEMPLATE_VERSION = 'v3'\n")
    with pytest.raises(SystemExit, match="lacks"):
        le.load_laya_text(bad)
