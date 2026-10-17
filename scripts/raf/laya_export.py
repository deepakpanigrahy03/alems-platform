#!/usr/bin/env python3
"""
laya_export.py (1.2.0): read only export of recovery attempts to JSONL for Laya.

One example per recovery attempt (attempt_number >= 2) of a goal listed in
the goals CSV. Text is produced only by R6's laya_text module (template v3,
alems_plugin_bfcl/laya_text.py), the same functions the controller uses at
decision time, so training and decision texts are byte identical:

    ctx  = failure_context(messages, cls, harness_error)   # stored runs
    js   = context_json(ctx)
    text = laya_text(js, option, attempt)

messages are the agent context at the start of the attempt (the first LLM
prompt of its run); harness_error is the error message of the last failed
LLM call of attempt 1. When the attempt carries a raf.failure_context
annotation, the parity gate (laya_parity.py) checks that both give the same
context hash.

The store is opened with URI mode=ro; nothing is written to it.
Spec: SPEC_RAF_R7_LAYA_HPRC.md 2.2, 4; contract raf.failure_context/1 (R6, Oct 16).
"""

import argparse
import csv
import hashlib
import importlib.util
import json
import sqlite3
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

EXPORT_VERSION = "1.2.0"
RESUME_DEPTHS = ("SR", "SG")
DEFAULT_LAYA_TEXT = Path(__file__).resolve().parents[2] / "alems-plugin-bfcl" / "alems_plugin_bfcl" / "laya_text.py"


def load_laya_text(path: Path):
    """
    Load R6's laya_text module by file path.

    By path, not by package import: the module is standard library only, and
    importing the alems_plugin_bfcl package would pull in the engine.
    """
    spec = importlib.util.spec_from_file_location("raf_laya_text", str(path))
    if spec is None or spec.loader is None:
        raise SystemExit("cannot load laya_text from %s" % path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name in ("failure_context", "context_json", "laya_text", "TEMPLATE_VERSION"):
        if not hasattr(mod, name):
            raise SystemExit("laya_text module lacks %s (%s)" % (name, path))
    return mod


def sha256(text: str) -> str:
    """Hex SHA-256 of a UTF-8 string, as the decider records it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def open_ro(store: str) -> sqlite3.Connection:
    """Open the store strictly read only; any write raises."""
    return sqlite3.connect("file:" + urllib.parse.quote(store) + "?mode=ro", uri=True)


def load_goals(path: str) -> Dict[int, Dict[str, str]]:
    """Goals CSV (goal_id, task, cls, point, policy, ...) keyed by goal_id."""
    with open(path, newline="") as fh:
        return {int(r["goal_id"]): r for r in csv.DictReader(fh)}


def split_policy(policy: str) -> Tuple[str, str]:
    """(depth, cache) from a policy label such as SR_cold."""
    if "_" not in policy:
        return policy, "unknown"
    depth, cache = policy.rsplit("_", 1)
    return depth, cache


def fetch_attempts(conn: sqlite3.Connection, goal_ids: List[int], judge: str) -> List[sqlite3.Row]:
    """Recovery attempts of the goals with their per attempt label (judge filtered)."""
    conn.row_factory = sqlite3.Row
    marks = ",".join("?" for _ in goal_ids)
    sql = ("SELECT ga.attempt_id, ga.goal_id, ga.attempt_number, ga.run_id, ga.failure_type, "
           "oq.pass_fail FROM goal_attempt ga LEFT JOIN output_quality oq "
           "ON oq.attempt_id = ga.attempt_id AND oq.judge_method = ? "
           "WHERE ga.attempt_number >= 2 AND ga.goal_id IN (" + marks + ") "
           "ORDER BY ga.goal_id, ga.attempt_number")
    return list(conn.execute(sql, [judge] + goal_ids))


def first_prompt(conn: sqlite3.Connection, run_id: int) -> Optional[str]:
    """First LLM prompt of a run: the agent context when the attempt starts."""
    row = conn.execute("SELECT prompt FROM llm_interactions WHERE run_id = ? "
                       "ORDER BY step_index, request_start_ns LIMIT 1", (run_id,)).fetchone()
    return row[0] if row else None


def attempt1_error(conn: sqlite3.Connection, goal_id: int) -> Optional[str]:
    """Error message of the last failed LLM call of attempt 1 (the harness error)."""
    row = conn.execute(
        "SELECT li.error_message FROM goal_attempt ga JOIN llm_interactions li ON li.run_id = ga.run_id "
        "WHERE ga.goal_id = ? AND ga.attempt_number = 1 AND li.error_message IS NOT NULL "
        "AND li.error_message != '' ORDER BY li.request_start_ns DESC LIMIT 1", (goal_id,)).fetchone()
    return row[0] if row else None


def build_record(conn, row, goal, args, lt, stats) -> Optional[Dict[str, Any]]:
    """One JSONL record, or None (counted) when label or context is missing."""
    if row["pass_fail"] is None:
        stats["no_label"] += 1  # never defaulted to 0 (MIC-1)
        return None
    prompt = first_prompt(conn, row["run_id"])
    if prompt is None:
        stats["no_prompt"] += 1
        return None
    try:
        messages = json.loads(prompt)
        if not isinstance(messages, list):
            raise ValueError("prompt is not a message list")
    except ValueError:
        stats["bad_prompt"] += 1
        return None
    # The single extraction path shared with the controller.
    ctx = lt.failure_context(messages, goal["cls"], attempt1_error(conn, row["goal_id"]))
    ctx_json = lt.context_json(ctx)
    option = goal["policy"]
    text = lt.laya_text(ctx_json, option, int(row["attempt_number"]))
    depth, cache = split_policy(option)
    label = int(row["pass_fail"])
    stats["label_pos" if label else "label_neg"] += 1
    stats["error_" + str(ctx.get("error_source"))] = stats.get("error_" + str(ctx.get("error_source")), 0) + 1
    if row["failure_type"] and row["failure_type"] != goal["cls"]:
        stats["class_mismatch"] += 1  # reported; the CSV class is authoritative
    key = "%s:%d:%d" % (args.source, row["goal_id"], row["attempt_number"])
    return {
        "example_id": hashlib.sha256(key.encode()).hexdigest()[:16],
        "decision": args.decision, "template_version": lt.TEMPLATE_VERSION,
        "export_version": EXPORT_VERSION, "source": args.source,
        "task": goal["task"], "goal_id": row["goal_id"], "attempt_id": row["attempt_id"],
        "attempt": row["attempt_number"],
        "cls": ctx.get("cls"),        # observable class (from failure_context), used by Beta and splits
        "cls_plan": goal["cls"],      # experiment label (may carry persistent_), metadata only
        "point": goal.get("point"),  # metadata for analysis only; never in ctx or text
        "policy": option, "depth": depth, "cache": cache, "is_resume": depth in RESUME_DEPTHS,
        "label": label, "text": text, "n_chars": len(text),
        "ctx_json": ctx_json, "ctx_sha256": sha256(ctx_json), "text_sha256": sha256(text),
        "error_source": ctx.get("error_source"),
        "exported_at": datetime.now(timezone.utc).isoformat(),
    }


def export(args: argparse.Namespace) -> Dict[str, Any]:
    """Run the export; returns the summary counts."""
    lt = load_laya_text(Path(args.laya_text))
    goals = load_goals(args.goals_csv)
    conn = open_ro(args.store)
    stats = {"attempts": 0, "written": 0, "no_label": 0, "no_prompt": 0, "bad_prompt": 0,
             "class_mismatch": 0, "label_pos": 0, "label_neg": 0}
    with open(args.out, "w") as out:
        for row in fetch_attempts(conn, sorted(goals), args.judge):
            stats["attempts"] += 1
            rec = build_record(conn, row, goals[row["goal_id"]], args, lt, stats)
            if rec is not None:
                out.write(json.dumps(rec, sort_keys=True) + "\n")
                stats["written"] += 1
    conn.close()
    stats.update({"export_version": EXPORT_VERSION, "template_version": lt.TEMPLATE_VERSION,
                  "laya_text_path": str(args.laya_text), "laya_text_sha256": sha256(Path(args.laya_text).read_text()),
                  "store": args.store, "goals_csv": args.goals_csv, "source": args.source})
    return stats


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Command line; every path is an argument except the default laya_text location."""
    p = argparse.ArgumentParser(description="read only export of recovery attempts for Laya")
    p.add_argument("--store", required=True)
    p.add_argument("--goals-csv", required=True)
    p.add_argument("--source", required=True, help="e1, e1b, e2, e3")
    p.add_argument("--out", required=True)
    p.add_argument("--decision", default="ear_recovery_success")
    p.add_argument("--judge", default="bfcl_state")
    p.add_argument("--laya-text", default=str(DEFAULT_LAYA_TEXT), help="R6's laya_text.py")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    """Export, then write the summary next to the JSONL."""
    args = parse_args(argv)
    stats = export(args)
    with open(args.out + ".summary.json", "w") as fh:
        json.dump(stats, fh, indent=2, sort_keys=True)
    json.dump(stats, sys.stdout, indent=2, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
