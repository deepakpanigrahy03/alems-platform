"""
core/attribution/rescore_judge.py: judge model verdicts for open tasks, second judge sample, kappa.

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.2.0

Spec: SPEC_rescore_judge_v1. Goals without a deterministic rule (config/rescore_rules.json) are sent
to a judge model with the rubric of their task type (config/rescore_judge.yaml). The judge sees the
task prompt and the final answer only, never the model name. A judge never grades an answer of its
own family (families from name patterns in the config; an unmatched name is refused, never guessed).
Every verdict is kept in rescore_judgments with its reason and raw reply (schema 141). Primary
verdicts set the goal's success under the configured criterion; second judge verdicts (a stratified
random sample) only feed the agreement report (Cohen's kappa). Dry run by default.
"""

import csv
import hashlib
import json
import math
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ENGINE_ROOT / "config" / "rescore_judge.yaml"
JSON_RE = re.compile(r"\{.*\}", re.S)
SQL_GOALS = ("SELECT g.goal_id, g.task_id, g.winning_run_id, g.success_assessed_by, e.model_name, g.workflow_type, "
             "(SELECT COUNT(DISTINCT a.goal_id) FROM v_goal_attempt a WHERE a.run_id = g.winning_run_id) shared "
             "FROM goal_execution g JOIN experiments e ON e.exp_id = g.exp_id ORDER BY g.goal_id")
SQL_TOOLS = ("SELECT oe.tool_name, oe.tool_success, oe.tool_result_rows FROM orchestration_events oe "
             "WHERE oe.run_id = ? AND oe.event_type = 'tool_call' ORDER BY oe.start_time_ns")
SQL_FIRST = ("SELECT li.prompt FROM llm_interactions li WHERE li.run_id = ? AND li.prompt IS NOT NULL "
             "ORDER BY li.interaction_id ASC LIMIT 1")


# ── configuration ────────────────────────────────────────────────────────
def load_config(path=None):
    # type: (Optional[str]) -> Dict[str, Any]
    """Judge config: judges, rubrics, prompt template, family patterns, pace, exclusions."""
    with open(path or DEFAULT_CONFIG) as fh:
        return yaml.safe_load(fh)


def family_of(name, patterns):
    # type: (Optional[str], Dict[str, List[str]]) -> Optional[str]
    """Family of a model name by the first matching pattern; None when no pattern matches."""
    for fam, pats in patterns.items():
        if any(re.search(p, name or "", re.I) for p in pats):
            return fam
    return None


def prompt_sha(cfg, rubric_key):
    # type: (Dict[str, Any], str) -> str
    """SHA-256 of the prompt template plus the rubric text (what the judge was asked)."""
    r = cfg["rubrics"][rubric_key]
    text = cfg["prompt_template"] + "\n" + r["version"] + "\n" + "\n".join(r["criteria"])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def rubric_for(task_id, categories, cfg):
    # type: (str, Dict[str, str], Dict[str, Any]) -> Optional[str]
    """Rubric key of a task by its category; None when the task is excluded or has no rubric."""
    if task_id in (cfg.get("exclude_tasks") or []):
        return None
    cat = categories.get(task_id)
    key = (cfg.get("category_rubric") or {}).get(cat, cat)
    return key if key in cfg["rubrics"] else (cfg.get("default_rubric") or None)


def _task_items():
    # type: () -> List[Dict[str, Any]]
    """Task entries of config/tasks.yaml."""
    with open(ENGINE_ROOT / "config" / "tasks.yaml") as fh:
        tasks = yaml.safe_load(fh)
    items = tasks.get("tasks", tasks) if isinstance(tasks, dict) else tasks
    return [t for t in items if isinstance(t, dict) and "id" in t]


def task_categories():
    # type: () -> Dict[str, str]
    """task_id -> category from config/tasks.yaml."""
    return {t["id"]: t.get("category") for t in _task_items()}


def task_prompts():
    # type: () -> Dict[str, str]
    """task_id -> the task's own prompt (tasks.yaml); benchmark tasks have none (prompt null)."""
    return {t["id"]: t["prompt"] for t in _task_items() if isinstance(t.get("prompt"), str) and t["prompt"].strip()}


def tool_task_ids():
    # type: () -> set
    """Tasks that need tools: tool_calls above 0, or a tool_sequence or tool_graph."""
    return {t["id"] for t in _task_items()
            if (t.get("tool_calls") or 0) > 0 or t.get("tool_sequence") or t.get("tool_graph")}


def tool_trace(con, run_id):
    # type: (Any, int) -> Tuple[str, int]
    """(trace text, number of tool calls) of a run; the store keeps no tool result text."""
    rows = con.execute(SQL_TOOLS, (run_id,)).fetchall()
    lines = ["%s: %s, %s rows" % (n, "ok" if ok == 1 else "failed", r if r is not None else "?")
             for n, ok, r in rows]
    return ("\n".join(lines) if lines else "no tool was called"), len(rows)


# ── judge call ───────────────────────────────────────────────────────────
def build_messages(cfg, rubric_key, task_prompt, answer, trace="this task uses no tools"):
    # type: (Dict[str, Any], str, str, str, str) -> List[Dict[str, str]]
    """Judge input: rubric, task and answer only (no model name or provider)."""
    r = cfg["rubrics"][rubric_key]
    body = cfg["prompt_template"].format(criteria="\n".join("- " + c for c in r["criteria"]),
                                         task=(task_prompt or "")[: cfg["max_chars"]],
                                         answer=(answer or "")[: cfg["max_chars"]], trace=trace)
    return [{"role": "user", "content": body}]


def parse_verdict(text):
    # type: (Optional[str]) -> Optional[Dict[str, Any]]
    """{"pass", "score", "reason"} from the reply; None when it is not that object."""
    m = JSON_RE.search(text or "")
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
    except ValueError:
        return None
    if v.get("pass") not in (0, 1) or not isinstance(v.get("reason"), str):
        return None
    score = v.get("score")
    v["score"] = float(score) if isinstance(score, (int, float)) and 0 <= score <= 1 else None
    return v


def http_call(judge, messages, timeout_s):
    # type: (Dict[str, Any], List[Dict[str, str]], float) -> Tuple[int, Dict[str, str], str]
    """One chat completion; returns (status, headers, content or body)."""
    import requests
    key = os.environ.get(judge["api_key_env"]) if judge.get("api_key_env") else None
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    payload = dict({"model": judge["model"], "messages": messages, "temperature": 0,
                    "max_tokens": judge.get("max_tokens", 400)}, **(judge.get("extra_body") or {}))
    r = requests.post(judge["base_url"].rstrip("/") + "/chat/completions", json=payload,
                      headers=headers, timeout=timeout_s)
    if r.status_code != 200:
        return r.status_code, dict(r.headers), r.text[:300]
    msg = (r.json().get("choices") or [{}])[0].get("message") or {}
    return 200, dict(r.headers), msg.get("content") or ""


def call_with_retry(judge, messages, pace, call=None, sleep=None):
    # type: (Dict[str, Any], List[Dict[str, str]], Dict[str, Any], Callable, Callable) -> Tuple[Optional[str], str]
    """Content of the reply, or None with the reason; 429 and 5xx retried with backoff (Retry-After honoured)."""
    call, sleep = call or http_call, sleep or time.sleep   # resolved at call time (tests patch them)
    last = "no_call"
    for delay in [0] + list(pace["backoff_s"]):
        if delay:
            sleep(delay)
        try:
            status, headers, body = call(judge, messages, pace["timeout_s"])
        except Exception as exc:          # network error: retried like a 5xx
            status, headers, body = 599, {}, str(exc)
        if status == 200:
            return body, "ok"
        last = "http_%d" % status
        if status != 429 and status < 500:
            return None, last             # a client error does not improve by waiting
        ra = headers.get("Retry-After")
        if ra and ra.isdigit():
            sleep(int(ra))
    return None, "judge_unavailable:" + last


def judge_once(judge, cfg, rubric_key, task_prompt, answer, call=None, sleep=None, trace="this task uses no tools"):
    # type: (...) -> Tuple[Optional[Dict[str, Any]], str, Optional[str]]
    """(verdict or None, reason code, raw reply); an invalid reply is asked once more, then NULL."""
    msgs = build_messages(cfg, rubric_key, task_prompt, answer, trace)
    raw = None
    for _ in range(2):
        raw, why = call_with_retry(judge, msgs, cfg["pace"], call, sleep)
        if raw is None:
            return None, why, None
        v = parse_verdict(raw)
        if v is not None:
            return v, "ok", raw
    return None, "judge_invalid_output", raw


# ── selection ────────────────────────────────────────────────────────────
def candidates(con, cfg, rules, categories, tool_tasks=frozenset()):
    # type: (Any, Dict[str, Any], Dict[str, Any], Dict[str, str]) -> List[Dict[str, Any]]
    """Completed goals with no deterministic rule, not shared, not excluded, with a rubric."""
    from core.attribution import rescore as rs
    out = []
    for row in con.execute(SQL_GOALS):
        g = dict(zip(("goal_id", "task_id", "run_id", "assessed_by", "model_name", "workflow", "shared"), row))
        if g["run_id"] is None or (g["shared"] or 0) > 1 or rs.rule_for(g["task_id"] or "", rules):
            continue
        g["rubric"] = rubric_for(g["task_id"] or "", categories, cfg)
        if g["rubric"]:
            g["category"] = categories.get(g["task_id"])
            g["tool_task"] = g["task_id"] in tool_tasks
            out.append(g)
    return out


def stratified_sample(goals, frac, seed):
    # type: (List[Dict[str, Any]], float, int) -> List[Dict[str, Any]]
    """frac of the goals per task category (at least one per category), seeded."""
    rng, by = random.Random(seed), {}
    for g in goals:
        by.setdefault(g["category"], []).append(g)
    out = []
    for cat in sorted(by, key=str):
        grp = sorted(by[cat], key=lambda g: g["goal_id"])
        out += rng.sample(grp, max(1, int(round(frac * len(grp)))))
    return sorted(out, key=lambda g: g["goal_id"])


def pick_judge(cfg, role, answer_family):
    # type: (Dict[str, Any], str, Optional[str]) -> Dict[str, Any]
    """The judge for an answer; raises when the family rule would be broken or a family is unknown."""
    if answer_family is None:
        raise ValueError("answer model family unknown: add a pattern in rescore_judge.yaml")
    if role == "primary":
        j = cfg["judges"]["primary"]
    else:
        by = cfg["judges"]["second_by_answer_family"]
        j = cfg["judges"][by.get(answer_family, by["default"])]
    if j["family"] == answer_family:
        raise ValueError("judge %s would grade its own family %s" % (j["model"], answer_family))
    return j


def assessed_by(j, rubric_version, sha, date):
    # type: (Dict[str, Any], str, str, str) -> str
    """rescore:v1:judge=<model>:rev=<rev>:thinking=<on|off>:rubric=<ver>:prompt=<sha>:date=<day>."""
    return "rescore:v1:judge=%s:rev=%s:thinking=%s:rubric=%s:prompt=%s:date=%s" % (
        j["model"], j.get("rev") or date, j.get("thinking", "off"), rubric_version, sha, date)


# ── kappa ────────────────────────────────────────────────────────────────
def cohen_kappa(pairs):
    # type: (List[Tuple[int, int]]) -> Tuple[Optional[float], Optional[float], int]
    """(kappa, 95 % half width, n) for binary verdict pairs; None when undefined."""
    n = len(pairs)
    if n == 0:
        return None, None, 0
    po = sum(1 for a, b in pairs if a == b) / n
    pa, pb = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    if pe >= 1:
        return None, None, n              # one class only: kappa undefined
    k = (po - pe) / (1 - pe)
    se = math.sqrt(po * (1 - po) / (n * (1 - pe) ** 2))
    return k, 1.96 * se, n


# ── store ────────────────────────────────────────────────────────────────
def write_judgment(con, row):
    # type: (Any, Dict[str, Any]) -> None
    """One verdict row (schema 141); never changes goal success."""
    cols = ("goal_id", "judge_role", "judge_model", "judge_rev", "judge_family", "answer_family",
            "rubric_version", "prompt_sha256", "pass", "score", "reason", "raw_json", "assessed_at_utc",
            "assessed_by", "null_reason")
    con.execute("INSERT INTO rescore_judgments (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                tuple(row.get(c) for c in cols))


def write_success(con, goal_id, verdict_pass, criterion, by):
    # type: (Any, int, Optional[int], str, str) -> None
    """Primary verdict as the goal's success; a goal assessed by a deterministic rescore rule is never changed."""
    con.execute("UPDATE goal_execution SET success_assessed = ?, success_criterion = ?, success_assessed_by = ? "
                "WHERE goal_id = ? AND (success_assessed_by IS NULL OR success_assessed_by NOT LIKE 'rescore:%' "
                "OR success_assessed_by LIKE 'rescore:v1:judge=%')", (verdict_pass, criterion, by, goal_id))


# ── command ──────────────────────────────────────────────────────────────
def _done(con, role, sha_by_goal):
    # type: (Any, str, Dict[int, str]) -> set
    """Goals with a stored verdict for this role and the same prompt hash (resume)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rescore_judgments'").fetchone():
        return set()                      # store before schema 141: nothing judged yet (dry run still works)
    rows = con.execute("SELECT goal_id, prompt_sha256 FROM rescore_judgments WHERE judge_role = ? AND (pass IS NOT NULL "
                       "OR null_reason IN ('no_tools_in_workflow', 'tools_not_executed'))", (role,)).fetchall()
    return {g for g, sha in rows if sha_by_goal.get(g) == sha}


def _verdict_row(g, role, j, cfg, v, why, raw, date, answer="", trace=""):
    # type: (...) -> Dict[str, Any]
    """The rescore_judgments row of one verdict (pass NULL with null_reason when no verdict)."""
    r = cfg["rubrics"][g["rubric"]]
    return {"goal_id": g["goal_id"], "judge_role": role, "judge_model": j["model"], "judge_rev": j.get("rev") or date,
            "judge_family": j["family"], "answer_family": g["family"], "rubric_version": r["version"],
            "prompt_sha256": g["sha"], "pass": v["pass"] if v else None, "score": v["score"] if v else None,
            "reason": v["reason"] if v else None, "raw_json": raw, "assessed_at_utc": time.time_ns(),
            "assessed_by": assessed_by(j, r["version"], g["sha"], date), "null_reason": None if v else why,
            "answer_excerpt": (answer or "")[:600], "trace": trace}


def _prepare(con, cfg, a):
    # type: (Any, Dict[str, Any], Any) -> List[Dict[str, Any]]
    """Candidate goals with family, judge (family rule checked for all before any call) and prompt hash."""
    from core.attribution import rescore as rs
    rules = json.load(open(a.rules))
    goals = candidates(con, cfg, rules, task_categories(), tool_task_ids())
    prompts = task_prompts()
    for g in goals:
        g["task_prompt"] = prompts.get(g["task_id"])   # never the agent's planner prompt
    if a.judge == "second":
        primaried = {r[0] for r in con.execute("SELECT goal_id FROM rescore_judgments WHERE judge_role = "
                                               "'primary' AND pass IS NOT NULL")}
        goals = stratified_sample([g for g in goals if g["goal_id"] in primaried], a.sample, a.seed)
    for g in goals:
        g["family"] = family_of(g["model_name"], cfg["families"])
        g["judge"] = pick_judge(cfg, a.judge, g["family"])    # raises before any call when the rule breaks
        g["sha"] = prompt_sha(cfg, g["rubric"])
    return goals[: a.limit] if a.limit else goals


def _judge_all(con, cfg, goals, role, date, sleep=None, call=None):
    # type: (...) -> List[Dict[str, Any]]
    """Verdict rows for the goals (paced); nothing is written here."""
    from core.attribution import rescore as rs
    call, sleep = call or http_call, sleep or time.sleep
    pace_s = 60.0 / float(cfg["pace"]["max_requests_per_min"])
    rows = []
    for i, g in enumerate(goals):
        if i:
            sleep(pace_s)
        r = con.execute(SQL_FIRST, (g["run_id"],)).fetchone()
        ans = con.execute(rs.SQL_LAST, (g["run_id"],)).fetchone()
        answer = ans[0] if ans else ""
        trace, n_tools = tool_trace(con, g["run_id"]) if g.get("tool_task") else ("this task uses no tools", 0)
        skip = _no_tool_reason(g, n_tools)
        if skip:                          # option B: no correctness without tools, no judge call
            rows.append(_verdict_row(g, role, g["judge"], cfg, None, skip, None, date, answer, trace))
            print("  goal %d  %s" % (g["goal_id"], skip))
            continue
        task_text = g.get("task_prompt") or (r[0] if r else "")   # benchmark tasks: the first call is the question
        v, why, raw = judge_once(g["judge"], cfg, g["rubric"], task_text, answer, call, sleep, trace)
        rows.append(_verdict_row(g, role, g["judge"], cfg, v, why, raw, date, answer, trace))
        print("  goal %d  %s  %s" % (g["goal_id"], "pass" if v and v["pass"] else ("fail" if v else why),
                                      (v or {}).get("reason", "")[:90]))
    return rows


def _no_tool_reason(g, n_tools):
    # type: (Dict[str, Any], int) -> Optional[str]
    """Option B: a tool task in a linear run, or an agentic run whose tools never ran, has no correctness."""
    if not g.get("tool_task"):
        return None
    if g.get("workflow") == "linear":
        return "no_tools_in_workflow"
    return "tools_not_executed" if n_tools == 0 else None


def write_handcheck(path, rows, n, seed):
    # type: (str, List[Dict[str, Any]], int, int) -> None
    """n random verdicts (with answer and trace excerpt) for a human agreement check."""
    judged = [r for r in rows if r["pass"] is not None]
    pick = random.Random(seed).sample(judged, min(n, len(judged)))
    keys = ["goal_id", "rubric_version", "trace", "answer_excerpt", "pass", "reason", "human_agrees_1_or_0"]
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(keys)
        for r in sorted(pick, key=lambda x: x["goal_id"]):
            w.writerow([r.get(k, "") for k in keys])
    print("hand check %s (%d verdicts)" % (path, len(pick)))


def _write_audit(path, rows):
    # type: (str, List[Dict[str, Any]]) -> None
    keys = ["goal_id", "judge_role", "judge_model", "answer_family", "rubric_version", "pass", "score",
            "reason", "null_reason"]
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(keys)
        for r in rows:
            w.writerow([r.get(k) for k in keys])
    print("audit %s" % path)


def report_kappa(con):
    # type: (Any) -> int
    """Agreement of primary and second verdicts, overall and per family of the second judge."""
    rows = con.execute("SELECT p.pass, s.pass, s.judge_model FROM rescore_judgments p JOIN rescore_judgments s "
                       "ON s.goal_id = p.goal_id AND s.judge_role = 'second' WHERE p.judge_role = 'primary' "
                       "AND p.pass IS NOT NULL AND s.pass IS NOT NULL").fetchall()
    k, hw, n = cohen_kappa([(a, b) for a, b, _ in rows])
    if k is None:
        print("kappa: not defined (%d pairs)" % n)
        return 0
    print("kappa %.3f +/- %.3f (95 %%), %d pairs" % (k, hw, n))
    for model in sorted({m for _, _, m in rows}):
        km, hm, nm = cohen_kappa([(a, b) for a, b, mm in rows if mm == model])
        print("  second judge %s: %s, %d pairs" % (model, "undefined" if km is None else "%.3f" % km, nm))
    return 0


def handle(a, store):
    # type: (Any, str) -> int
    """alems rescore --judge primary|second [--sample F --seed N] [--limit N] [--apply] | --kappa."""
    import sqlite3
    cfg = load_config(a.judge_config)
    con = sqlite3.connect("file:%s?mode=ro" % store, uri=True)
    if a.kappa:
        return report_kappa(con)
    try:
        goals = _prepare(con, cfg, a)
    except ValueError as exc:
        print("STOP  %s" % exc)
        return 2
    sha_by_goal = {g["goal_id"]: g["sha"] for g in goals}
    done = _done(con, a.judge, sha_by_goal)
    goals = [g for g in goals if g["goal_id"] not in done]
    print("store %s\njudge %s: %d goals to judge (%d already judged with this prompt)"
          % (store, a.judge, len(goals), len(done)))
    date = time.strftime("%Y-%m-%d")
    rows = _judge_all(con, cfg, goals, a.judge, date)
    print("verdicts: pass %d  fail %d  NULL %d" % (sum(1 for r in rows if r["pass"] == 1),
                                                  sum(1 for r in rows if r["pass"] == 0),
                                                  sum(1 for r in rows if r["pass"] is None)))
    if a.audit:
        _write_audit(a.audit, rows)
    if getattr(a, "handcheck", None):
        write_handcheck(a.handcheck_out, rows, a.handcheck, a.seed)
    if not a.apply:
        print("dry run: nothing written. Add --apply.")
        return 0
    con.close()
    con = sqlite3.connect(store)
    for r in rows:
        write_judgment(con, r)
        if a.judge == "primary":
            write_success(con, r["goal_id"], r["pass"], cfg["criterion"], r["assessed_by"])
    con.commit()
    print("applied: %d verdicts" % len(rows))
    return 0
