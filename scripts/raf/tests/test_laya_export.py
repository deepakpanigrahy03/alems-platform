"""
Tests for laya_export.py on a fixture store. No GPU, no network, no live DB.

Run: pytest scripts/raf/tests/test_laya_export.py -q
"""

import csv
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import laya_export as le  # noqa: E402

ERR_TOOL = {"role": "tool", "name": "startEngine",
            "content": json.dumps({"error": "Must press the brake fully."})}
RESUME_CTX = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "Start the car please."},
    {"role": "assistant", "content": "Starting.",
     "tool_calls": [{"function": {"name": "startEngine", "arguments": "{}"}}]},
    ERR_TOOL,
    {"role": "assistant", "content": "Pressing brake.",
     "tool_calls": [{"function": {"name": "pressBrakePedal", "arguments": "{\"p\": 1.0}"}}]},
    {"role": "tool", "name": "pressBrakePedal",
     "content": "{\"status\": \"pressed\"}\n" + le.FIXED_NOTICE},
]
RESTART_CTX = [{"role": "system", "content": "sys"},
               {"role": "user", "content": "Start the car please."}]


def make_store(path: Path) -> None:
    """Fixture store with only the columns the export reads."""
    c = sqlite3.connect(str(path))
    c.executescript("""
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INT,
      run_id INT, attempt_number INT, failure_type TEXT);
    CREATE TABLE output_quality (attempt_id INT, judge_method TEXT, pass_fail INT);
    CREATE TABLE llm_interactions (run_id INT, step_index INT,
      request_start_ns INT, prompt TEXT, error_message TEXT);
    """)
    rows = [  # attempt_id, goal, run, attempt, failure_type
        (1, 10, 100, 1, "tool_error"), (2, 10, 101, 2, "tool_error"),
        (3, 11, 110, 1, "timeout"), (4, 11, 111, 2, "timeout"),
        (5, 12, 120, 2, "timeout"),          # no label: skipped
        (6, 99, 990, 2, "timeout"),          # not in CSV: excluded
    ]
    c.executemany("INSERT INTO goal_attempt VALUES (?,?,?,?,?)", rows)
    c.executemany("INSERT INTO output_quality VALUES (?,?,?)",
                  [(2, "bfcl_state", 0), (4, "bfcl_state", 1),
                   (4, "other_judge", 0), (6, "bfcl_state", 1)])
    c.executemany("INSERT INTO llm_interactions VALUES (?,?,?,?,?)", [
        (101, 2, 5, "not the first call", None),
        (101, 1, 9, json.dumps(RESUME_CTX), None),
        (110, 1, 3, "attempt 1 call", "Request timed out after 120 s"),
        (111, 1, 1, json.dumps(RESTART_CTX), None),
        (120, 1, 1, json.dumps(RESTART_CTX), None),
    ])
    c.commit()
    c.close()


def make_csv(path: Path) -> None:
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["goal_id", "task", "cls", "point", "policy"])
        w.writerow([10, "bfcl_task_A", "tool_error", "early", "SR_warm"])
        w.writerow([11, "bfcl_task_B", "timeout", "late", "FR_cold"])
        w.writerow([12, "bfcl_task_C", "timeout", "late", "SR_cold"])


@pytest.fixture
def run(tmp_path):
    store, goals, out = tmp_path / "s.db", tmp_path / "g.csv", tmp_path / "o.jsonl"
    make_store(store)
    make_csv(goals)
    le.main(["--store", str(store), "--goals-csv", str(goals),
             "--source", "pilot", "--out", str(out)])
    recs = [json.loads(l) for l in out.read_text().splitlines()]
    summary = json.loads((tmp_path / "o.jsonl.summary.json").read_text())
    return store, {r["goal_id"]: r for r in recs}, summary


def test_read_only_refuses_write(run):
    store, _, _ = run
    conn = le.open_ro(str(store))
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO output_quality VALUES (1,'x',1)")


def test_selection_and_labels(run):
    _, recs, summary = run
    assert sorted(recs) == [10, 11]          # 12 unlabelled, 99 not in CSV
    assert recs[10]["label"] == 0 and recs[11]["label"] == 1
    assert summary["no_label"] == 1 and summary["written"] == 2


def test_label_ignores_other_judge(run):
    _, recs, _ = run
    assert recs[11]["label"] == 1            # other_judge row with 0 not used


def test_first_call_used_and_error_found(run):
    _, recs, _ = run
    t = recs[10]["text"]
    assert "not the first call" not in t
    assert "error: startEngine: Must press the brake fully." in t
    assert recs[10]["error_source"] == "tool_json"


def test_notice_stripped_and_flagged(run):
    _, recs, summary = run
    assert le.FIXED_NOTICE not in recs[10]["text"]
    assert recs[10]["notice_present"] is True and summary["notice_present"] == 1


def test_context_error_wins_over_harness(run):
    _, recs, _ = run
    assert recs[10]["error_source"] == "tool_json" and recs[11]["is_resume"] is False


def test_harness_error_fallback(run):
    _, recs, summary = run
    assert "error: harness: Request timed out after 120 s" in recs[11]["text"]
    assert recs[11]["error_source"] == "attempt1_error_message"
    assert summary["attempt1_error_message"] == 1 and summary["tool_json"] == 1


def test_no_ids_in_text(run):
    _, recs, _ = run
    for r in recs.values():
        assert r["task"] not in r["text"]
        assert "goal" not in r["text"]


def test_header_option(run):
    _, recs, _ = run
    assert "option: SR,warm | attempt: 2" in recs[10]["text"]


def test_truncation_within_budget():
    b = le.Budget(None)
    text, cut = b.cut("x" * 10000, 100)
    assert cut and b.count(text) <= 100 and le.TRUNC_MARK in text


def test_unknown_depth_passes_through():
    assert le.split_policy("SG_warm") == ("SG", "warm")
