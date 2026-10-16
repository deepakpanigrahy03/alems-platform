#!/usr/bin/env python3
"""
laya_export.py: read only export of recovery attempts to JSONL for Laya.

One example per recovery attempt (attempt_number >= 2) of a goal listed in
the goals CSV. The text is rebuilt from the first LLM call of the attempt,
which is the context the agent actually sees when recovery begins.

The store is opened with URI mode=ro. Nothing is written to it: no temp
tables, no CSV import. Output is JSONL plus a summary JSON.

Spec: SPEC_RAF_R7_LAYA_HPRC.md sections 2.2, 4, 4.1; coordinator decisions
of 2026-10-15 (notice stripping, resume subset flag).
"""

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

EXPORT_VERSION = "1.1.0"
TEMPLATE_VERSION = "v2"  # v2: harness error of attempt 1 when the context holds none (export 1.1.0)

# The exact fixed retry notice appended by the harness under resume.
# Only this line is stripped: it encodes the option, which the header already
# carries. Option specific text (SG state summary, localized notice) is the
# substance of those options and is never stripped.
FIXED_NOTICE = "[notice] The previous step failed with an error and is being retried."

# Depths that keep the failed history in context. Metrics are also reported
# on this subset, where the estimate actually matters.
RESUME_DEPTHS = ("SR", "SG")

# Field budgets in model tokens; the header is never truncated.
BUDGET_TOTAL = 1024
BUDGET_ERROR = 256
BUDGET_USER = 256
CHARS_PER_TOKEN = 4  # fallback only when no tokenizer is given
TRUNC_MARK = " [...] "


def open_ro(store: str) -> sqlite3.Connection:
    """
    Open the store strictly read only.

    Args:
        store: filesystem path of the SQLite store.

    Returns:
        A connection on which any write raises sqlite3.OperationalError.
    """
    # Quote the path so spaces or special characters cannot break the URI.
    uri = "file:" + urllib.parse.quote(store) + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def load_goals(path: str) -> Dict[int, Dict[str, str]]:
    """
    Read the goals CSV (goal_id, task, cls, point, policy, ...).

    Returns:
        Map goal_id to the row; only these goals are exported.
    """
    goals = {}
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            goals[int(row["goal_id"])] = row
    return goals


def split_policy(policy: str) -> Tuple[str, str]:
    """
    Split a policy label like SR_cold into (depth, cache).

    Unknown depths (for example SG in E1b) pass through unchanged, so new
    options need no code change here.
    """
    if "_" not in policy:
        return policy, "unknown"
    depth, cache = policy.rsplit("_", 1)
    return depth, cache


def fetch_attempts(conn: sqlite3.Connection, goal_ids: List[int],
                   judge: str) -> List[sqlite3.Row]:
    """
    Recovery attempts of the given goals with their per attempt label.

    The label join is on attempt_id and filtered by judge_method, so a goal
    level or other judge row can never become the label.
    """
    conn.row_factory = sqlite3.Row
    marks = ",".join("?" for _ in goal_ids)
    sql = (
        "SELECT ga.attempt_id, ga.goal_id, ga.attempt_number, ga.run_id, "
        "ga.failure_type, oq.pass_fail "
        "FROM goal_attempt ga "
        "LEFT JOIN output_quality oq "
        "  ON oq.attempt_id = ga.attempt_id AND oq.judge_method = ? "
        "WHERE ga.attempt_number >= 2 AND ga.goal_id IN (" + marks + ") "
        "ORDER BY ga.goal_id, ga.attempt_number"
    )
    return list(conn.execute(sql, [judge] + goal_ids))


def first_prompt(conn: sqlite3.Connection, run_id: int) -> Optional[str]:
    """First LLM prompt of a run: the context at the start of recovery."""
    row = conn.execute(
        "SELECT prompt FROM llm_interactions WHERE run_id = ? "
        "ORDER BY step_index, request_start_ns LIMIT 1", (run_id,)
    ).fetchone()
    return row[0] if row else None


def attempt1_error(conn: sqlite3.Connection, goal_id: int) -> Optional[str]:
    """
    Error message of the last failed LLM call of attempt 1 of this goal.

    Model call failures (timeout, rate limit, API error, crash, JSON parse)
    never become a message in the agent context; the harness still knows
    the error at decision time, so it is a fair input (R6 FailureState).
    """
    row = conn.execute(
        "SELECT li.error_message FROM goal_attempt ga "
        "JOIN llm_interactions li ON li.run_id = ga.run_id "
        "WHERE ga.goal_id = ? AND ga.attempt_number = 1 "
        "AND li.error_message IS NOT NULL AND li.error_message != '' "
        "ORDER BY li.request_start_ns DESC LIMIT 1", (goal_id,)
    ).fetchone()
    return row[0] if row else None


def content_text(msg: Dict[str, Any]) -> str:
    """Plain text of a message; list contents are joined, None is empty."""
    content = msg.get("content")
    if content is None:
        return ""
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict)]
        return " ".join(parts)
    return str(content)


def render_agent(msg: Dict[str, Any]) -> str:
    """Assistant message as text: prose plus tool calls name(args)."""
    text = content_text(msg).strip()
    calls = []
    for call in msg.get("tool_calls") or []:
        fn = call.get("function", {})
        calls.append("call %s(%s)" % (fn.get("name", "?"), fn.get("arguments", "")))
    return " ".join([t for t in [text] + calls if t])


def strip_notice(messages: List[Dict[str, Any]]) -> bool:
    """
    Remove the exact fixed notice line from every message, in place.

    Returns:
        True if the notice was present anywhere.
    """
    found = False
    for msg in messages:
        text = msg.get("content")
        if not isinstance(text, str) or FIXED_NOTICE not in text:
            continue
        found = True
        # Drop the line together with the newline that introduced it.
        text = text.replace("\n" + FIXED_NOTICE, "").replace(FIXED_NOTICE, "")
        msg["content"] = text
    return found


def find_error(messages: List[Dict[str, Any]]) -> Tuple[str, str]:
    """
    Last tool error the agent saw.

    Returns:
        (error text, source) with source tool_json, tool_text, or none.
    """
    for msg in reversed(messages):
        if msg.get("role") != "tool":
            continue
        text = content_text(msg)
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict) and "error" in data:
            return "%s: %s" % (msg.get("name", "tool"), data["error"]), "tool_json"
        if '"error"' in text:
            return "%s: %s" % (msg.get("name", "tool"), text), "tool_text"
    return "none", "none"


def extract_fields(prompt: str) -> Dict[str, Any]:
    """
    Parse the stored JSON message list into the template fields.

    Raises:
        ValueError if the prompt is not a JSON list of messages.
    """
    messages = json.loads(prompt)
    if not isinstance(messages, list):
        raise ValueError("prompt is not a message list")
    notice = strip_notice(messages)
    error, error_source = find_error(messages)
    users = [content_text(m) for m in messages if m.get("role") == "user"]
    agents = [render_agent(m) for m in messages if m.get("role") == "assistant"]
    return {
        "error": error,
        "error_source": error_source,
        "last_user": users[-1] if users else "none",
        "last_agent": " || ".join(agents[-2:]) if agents else "none",
        "notice_present": notice,
    }


class Budget:
    """Token counting with a real tokenizer, or a character fallback."""

    def __init__(self, tokenizer_path: Optional[str]):
        self.tok = None
        self.mode = "chars"
        if tokenizer_path:
            # Imported lazily so the export runs without transformers.
            from transformers import AutoTokenizer
            self.tok = AutoTokenizer.from_pretrained(tokenizer_path)
            self.mode = "tokenizer"

    def count(self, text: str) -> int:
        """Number of tokens in text (estimated in chars mode)."""
        if self.tok is None:
            return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN
        return len(self.tok.encode(text, add_special_tokens=False))

    def cut(self, text: str, limit: int) -> Tuple[str, bool]:
        """Keep head and tail within limit tokens; returns (text, truncated)."""
        if limit <= 0:
            return "", bool(text)
        if self.count(text) <= limit:
            return text, False
        # Shrink by characters until the token count fits; head and tail are
        # both kept because the error and the latest turn sit at the ends.
        keep = limit * CHARS_PER_TOKEN
        while keep > 0:
            half = keep // 2
            cand = text[:half] + TRUNC_MARK + text[-half:]
            if self.count(cand) <= limit:
                return cand, True
            keep = int(keep * 0.9)
        return "", True


def render(decision: str, meta: Dict[str, Any], fields: Dict[str, Any],
           budget: Budget) -> Tuple[str, Dict[str, bool]]:
    """
    Fill template v1 within the token budget.

    The text never carries energy, token counts, task id, goal id, or model.
    """
    header = (
        "decision: %s\nclass: %s | point: %s | option: %s,%s | attempt: %d"
        % (decision, meta["cls"], meta["point"], meta["depth"], meta["cache"],
           meta["attempt"])
    )
    error, t_err = budget.cut(fields["error"], BUDGET_ERROR)
    user, t_user = budget.cut(fields["last_user"], BUDGET_USER)
    # Separators and labels are counted inside the remainder estimate.
    fixed = header + "\nerror: " + error + "\nlast_user: " + user + "\nlast_agent: "
    agent, t_agent = budget.cut(fields["last_agent"], BUDGET_TOTAL - budget.count(fixed))
    flags = {"error": t_err, "last_user": t_user, "last_agent": t_agent}
    return fixed + agent, flags


def export(args: argparse.Namespace) -> Dict[str, Any]:
    """Run the export; returns the summary counts."""
    goals = load_goals(args.goals_csv)
    budget = Budget(args.tokenizer)
    conn = open_ro(args.store)
    stats = {"attempts": 0, "written": 0, "no_label": 0, "no_prompt": 0,
             "bad_prompt": 0, "class_mismatch": 0, "label_pos": 0,
             "label_neg": 0, "resume_subset": 0, "notice_present": 0}
    rows = fetch_attempts(conn, sorted(goals), args.judge)
    with open(args.out, "w") as out:
        for row in rows:
            stats["attempts"] += 1
            rec = build_record(conn, row, goals[row["goal_id"]], args, budget, stats)
            if rec is None:
                continue
            out.write(json.dumps(rec, sort_keys=True) + "\n")
            stats["written"] += 1
    conn.close()
    stats.update({"export_version": EXPORT_VERSION, "template_version": TEMPLATE_VERSION,
                  "budget_mode": budget.mode, "store": args.store,
                  "goals_csv": args.goals_csv, "source": args.source})
    return stats


def build_record(conn, row, goal, args, budget, stats) -> Optional[Dict[str, Any]]:
    """One JSONL record, or None (counted) when label or context is missing."""
    if row["pass_fail"] is None:
        stats["no_label"] += 1  # never defaulted to 0 (MIC-1)
        return None
    prompt = first_prompt(conn, row["run_id"])
    if prompt is None:
        stats["no_prompt"] += 1
        return None
    try:
        fields = extract_fields(prompt)
    except ValueError:
        stats["bad_prompt"] += 1
        return None
    if fields["error_source"] == "none":
        err = attempt1_error(conn, row["goal_id"])
        if err:
            fields["error"], fields["error_source"] = "harness: " + err, "attempt1_error_message"
    stats[fields["error_source"]] = stats.get(fields["error_source"], 0) + 1
    depth, cache = split_policy(goal["policy"])
    if row["failure_type"] and row["failure_type"] != goal["cls"]:
        stats["class_mismatch"] += 1  # reported, CSV class is authoritative
    meta = {"cls": goal["cls"], "point": goal["point"], "depth": depth,
            "cache": cache, "attempt": row["attempt_number"]}
    text, flags = render(args.decision, meta, fields, budget)
    label = int(row["pass_fail"])
    stats["label_pos" if label else "label_neg"] += 1
    is_resume = depth in RESUME_DEPTHS
    stats["resume_subset"] += int(is_resume)
    stats["notice_present"] += int(fields["notice_present"])
    key = "%s:%d:%d" % (args.source, row["goal_id"], row["attempt_number"])
    return {
        "example_id": hashlib.sha256(key.encode()).hexdigest()[:16],
        "decision": args.decision, "template_version": TEMPLATE_VERSION,
        "export_version": EXPORT_VERSION, "source": args.source,
        "task": goal["task"], "goal_id": row["goal_id"],
        "attempt_id": row["attempt_id"], "attempt": row["attempt_number"],
        "cls": goal["cls"], "point": goal["point"], "policy": goal["policy"],
        "depth": depth, "cache": cache, "is_resume": is_resume,
        "label": label, "text": text, "n_chars": len(text),
        "truncated": flags, "error_source": fields["error_source"],
        "notice_present": fields["notice_present"],
        "exported_at": datetime.now(timezone.utc).isoformat(),
    }


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Command line; every path is an argument, nothing is hardcoded."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--store", required=True)
    p.add_argument("--goals-csv", required=True)
    p.add_argument("--source", required=True, help="pilot, e1, e1b, e2")
    p.add_argument("--out", required=True)
    p.add_argument("--decision", default="ear_recovery_success")
    p.add_argument("--judge", default="bfcl_state")
    p.add_argument("--tokenizer", default=None, help="Laya tokenizer dir (optional)")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point: export, then write the summary next to the JSONL."""
    args = parse_args(argv)
    stats = export(args)
    with open(args.out + ".summary.json", "w") as fh:
        json.dump(stats, fh, indent=2, sort_keys=True)
    json.dump(stats, sys.stdout, indent=2, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
