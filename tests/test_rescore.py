"""
Test: alems rescore scores stored answers and assesses goal success (dry run and apply).

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

import json
import sqlite3

from core.cli.cmd_rescore import handle_rescore

RULES = {"geography_qa": {"type": "contains", "expected": "Tokyo", "no_option_lists": True},
         "tg_single_calc": {"type": "tools_ok", "required": ["calculator"]},
         "literature_synthesis": {"type": "unknown", "why": "open text"}}


def _store(path):
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE goal_execution(goal_id INTEGER PRIMARY KEY, task_id, workflow_type, success INTEGER, "
        "winning_run_id, success_assessed, success_criterion, success_assessed_by);"
        "CREATE TABLE goal_attempt(attempt_id INTEGER PRIMARY KEY, goal_id, run_id, is_winning, pass_fail, normalized_score);"
        "CREATE TABLE llm_interactions(interaction_id INTEGER PRIMARY KEY, run_id, response);"
        "CREATE TABLE orchestration_events(run_id, event_type, tool_name, tool_success);"
        "INSERT INTO goal_execution VALUES (1,'geography_qa','linear',1,10,1,'completed','runtime'),"
        "(2,'geography_qa','agentic',1,20,1,'completed','runtime'),(3,'geography_qa','agentic',0,NULL,0,'completed','runtime'),"
        "(4,'tg_single_calc','agentic',1,40,1,'completed','runtime'),(5,'literature_synthesis','linear',1,50,1,'completed','runtime');"
        "INSERT INTO goal_attempt VALUES (1,1,10,1,NULL,NULL),(2,2,20,1,NULL,NULL),(3,3,-1,0,NULL,NULL),(4,4,40,1,NULL,NULL),(5,5,50,1,NULL,NULL);"
        "INSERT INTO llm_interactions VALUES (1,10,'The capital is Tokyo.'),(2,20,'(A) Tokyo (B) Kyoto'),(3,50,'an essay');"
        "INSERT INTO orchestration_events VALUES (40,'tool_call','calculator',1);")
    c.commit()
    c.close()


def _rows(path):
    c = sqlite3.connect(str(path))
    return c.execute("SELECT goal_id, success_assessed, success_criterion FROM goal_execution ORDER BY goal_id").fetchall()


def test_dry_run_writes_nothing_then_apply(tmp_path):
    db, rules, bak = tmp_path / "s.db", tmp_path / "r.json", tmp_path / "bak.db"
    _store(db)
    rules.write_text(json.dumps(RULES))
    assert handle_rescore(["--store", str(db), "--rules", str(rules)]) == 0
    assert _rows(db)[0] == (1, 1, "completed")            # dry run: unchanged
    assert handle_rescore(["--store", str(db), "--rules", str(rules), "--apply"]) == 2   # no backup: refused
    assert handle_rescore(["--store", str(db), "--rules", str(rules), "--apply", "--backup", str(bak)]) == 0
    assert bak.exists()
    assert _rows(db) == [(1, 1, "pass_fail"), (2, 0, "pass_fail"), (3, 0, "pass_fail"),
                         (4, 1, "pass_fail"), (5, None, "pass_fail")]
