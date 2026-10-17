#!/usr/bin/env python3
"""
laya_export_r3.py (r3.1.0): round 3 state export for Laya (offline research only).

Round 3 design (coordinator, Oct 17, preregistered): the input is the agent
state at the failure point. For every example of the round 2 export (same
2167 examples, same ids), this script adds raw state fields read from the
store:

    the failed attempt is attempt k minus 1 of the same goal; its last LLM
    call holds the state the controller sees when it decides
        user_turn       content of the last user message of that prompt
        tool_replies    contents of the last 3 tool messages (oldest first)
        calls_done      LLM calls made in the failed attempt
        context_tokens  prompt_tokens of that last call
        error           error_message of that call, else the last non empty
                        error of the failed attempt

Nothing after the decision is read (attempt k itself is never opened), and
no task id, point, checker output or plan class enters these fields. The
text, including the Beta prior line, is rendered by laya_cv_r3.py because the
prior depends on the fold.

The store is opened with URI mode=ro; nothing is written to it. Template r3
is never served; template v3 and its contract are unchanged.
"""

import argparse
import hashlib
import json
import sqlite3
import sys
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

EXPORT_VERSION = "r3.2.0"  # r3.2.0: last_call field (amendment Oct 17 13:35)
TEMPLATE_VERSION = "r3"
K_TOOL = 3
DROP = ("text", "ctx_json", "ctx_sha256", "text_sha256", "n_chars", "exported_at")


def open_ro(store: str) -> sqlite3.Connection:
    """Open the store strictly read only; any write raises."""
    conn = sqlite3.connect("file:" + urllib.parse.quote(store) + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def file_sha(path: str) -> str:
    """Hex SHA-256 of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def content_text(content: Any) -> str:
    """Message content as plain text (string, or a list of text parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and isinstance(p.get("text"), str):
                parts.append(p["text"])
            elif isinstance(p, str):
                parts.append(p)
        return " ".join(parts)
    return json.dumps(content, sort_keys=True)


def state_fields(messages: List[Dict]) -> Dict[str, Any]:
    """Last user turn and last K_TOOL tool replies of a message list."""
    user = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            user = content_text(m.get("content"))
            break
    tools = [content_text(m.get("content")) for m in messages
             if isinstance(m, dict) and m.get("role") == "tool"]
    return {"user_turn": user, "tool_replies": tools[-K_TOOL:], "last_call": last_tool_call(messages)}


def last_tool_call(messages: List[Dict]) -> str:
    """Last tool call in the prompt as name(arguments); amendment Oct 17 13:35."""
    for m in reversed(messages):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        calls = m.get("tool_calls") or []
        if calls:
            fn = (calls[-1] or {}).get("function") or {}
            args = fn.get("arguments")
            if not isinstance(args, str):
                args = json.dumps(args, sort_keys=True)
            return "%s(%s)" % (fn.get("name") or "", args or "")
    return ""


def failed_run(conn: sqlite3.Connection, goal_id: int, attempt: int) -> Optional[int]:
    """run_id of attempt k minus 1 of the goal (the attempt that failed)."""
    row = conn.execute("SELECT run_id FROM goal_attempt WHERE goal_id = ? AND attempt_number = ?",
                       (goal_id, attempt - 1)).fetchone()
    return row["run_id"] if row else None


def last_call(conn: sqlite3.Connection, run_id: int) -> Optional[sqlite3.Row]:
    """Last LLM call of a run."""
    return conn.execute("SELECT prompt, prompt_tokens, error_message FROM llm_interactions "
                        "WHERE run_id = ? ORDER BY step_index DESC, request_start_ns DESC LIMIT 1",
                        (run_id,)).fetchone()


def run_error(conn: sqlite3.Connection, run_id: int) -> str:
    """Last non empty error message of a run, or empty."""
    row = conn.execute("SELECT error_message FROM llm_interactions WHERE run_id = ? "
                       "AND error_message IS NOT NULL AND error_message != '' "
                       "ORDER BY step_index DESC, request_start_ns DESC LIMIT 1", (run_id,)).fetchone()
    return row["error_message"] if row else ""


def enrich(conn: sqlite3.Connection, rec: Dict, stats: Dict[str, int]) -> Optional[Dict]:
    """Round 3 record from a round 2 record, or None (counted)."""
    run_id = failed_run(conn, int(rec["goal_id"]), int(rec["attempt"]))
    if run_id is None:
        stats["no_failed_run"] += 1
        return None
    calls = conn.execute("SELECT COUNT(*) FROM llm_interactions WHERE run_id = ?", (run_id,)).fetchone()[0]
    call = last_call(conn, run_id)
    fields = {"user_turn": "", "tool_replies": [], "last_call": ""}
    tokens, estimated = 0, False
    if call is None:
        stats["no_calls"] += 1
    else:
        try:
            messages = json.loads(call["prompt"] or "[]")
            if not isinstance(messages, list):
                raise ValueError
            fields = state_fields(messages)
        except ValueError:
            stats["bad_prompt"] += 1
        tokens = int(call["prompt_tokens"] or 0)
        if not call["prompt_tokens"]:
            stats["no_prompt_tokens"] += 1
            tokens, estimated = len(call["prompt"] or "") // 4, True  # characters / 4
    err = (call["error_message"] if call is not None and call["error_message"] else "") or run_error(conn, run_id)
    if not err:
        # Fallback: the error R6's extraction found in the same pre decision prompt.
        try:
            err = json.loads(rec.get("ctx_json") or "{}").get("error") or ""
        except ValueError:
            err = ""
        if err:
            stats["error_from_ctx"] = stats.get("error_from_ctx", 0) + 1
    if not err:
        stats["no_error"] += 1
    if not fields["tool_replies"]:
        stats["no_tool_reply"] += 1
    if not fields["last_call"]:
        stats["no_last_call"] = stats.get("no_last_call", 0) + 1
    out = {k: v for k, v in rec.items() if k not in DROP}
    out.update(fields)
    out.update({"calls_done": int(calls), "context_tokens": tokens, "tokens_estimated": estimated, "error": err,
                "failed_run_id": run_id, "template_version": TEMPLATE_VERSION,
                "export_version": EXPORT_VERSION, "r2_export_version": rec.get("export_version"),
                "exported_at": datetime.now(timezone.utc).isoformat()})
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """Enrich every round 2 record; write JSONL plus a summary."""
    p = argparse.ArgumentParser(description="round 3 state export (read only)")
    p.add_argument("--store", required=True)
    p.add_argument("--r2-data", required=True, help="round 2 export JSONL (template v3)")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    conn = open_ro(a.store)
    stats = {"r2_records": 0, "written": 0, "no_failed_run": 0, "no_calls": 0, "bad_prompt": 0,
             "no_prompt_tokens": 0, "no_error": 0, "no_tool_reply": 0}
    with open(a.r2_data) as src, open(a.out, "w") as out:
        for line in src:
            if not line.strip():
                continue
            stats["r2_records"] += 1
            rec = enrich(conn, json.loads(line), stats)
            if rec is not None:
                out.write(json.dumps(rec, sort_keys=True) + "\n")
                stats["written"] += 1
    conn.close()
    stats.update({"export_version": EXPORT_VERSION, "template_version": TEMPLATE_VERSION,
                  "r2_data": a.r2_data, "r2_data_sha256": file_sha(a.r2_data), "store": a.store})
    with open(a.out + ".summary.json", "w") as fh:
        json.dump(stats, fh, indent=2, sort_keys=True)
    json.dump(stats, sys.stdout, indent=2, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
