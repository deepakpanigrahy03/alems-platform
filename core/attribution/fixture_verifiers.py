"""
core/attribution/fixture_verifiers.py: fixture_check and grounded_check verifiers (SPEC 46.18c, section 1).

Both read what the run stored: tool calls (orchestration_events: tool_name, tool_success, tool_args_json,
tool_result_json, fixture_version) and the final answer (last LLM response). Files the tools wrote are gone
after the work directory reset, so their content is read from the write call's arguments.

pre_snapshot: every verdict needs the run's tool calls to carry the frozen fixture_version
(config/benchmark_fixtures.yaml); otherwise verifier_failure with how pre_snapshot. With the frozen version,
stub and database results are deterministic, so stored results equal the canonical values.

fixture_check rule keys (all optional, all must hold):
  required        tools that must have run successfully
  distinct_endpoints  N: api_query must have hit at least N different endpoints
  values_from     {"tool", "endpoint", "keys"}: these values of the stored result must appear in the answer
  file_values     {"values", "min"}: at least min of these numbers appear in a written file or the answer
  files           filenames that must have been written (non empty)
  code_file       {"suffix", "functions": {name: cases}}: written python file passes code_exec cases
  derived_file    {"source", "target"}: numbers in target ground in numbers of source
  step_count      true: the answer states the number of tool calls the run made
grounded_check rule keys: required, plus a non empty written file; every cited number (ignoring integers
10 or less and years) in the written files and the answer matches a stored tool value, or a sum, mean,
difference or ratio of two stored values, within 1 percent. Evidence marks grounding, not quality.
A linear goal (one call, no tools) is not applicable: all outcome fields stay NULL.
Python 3.9 compatible.
"""

import itertools
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from core.attribution.verifiers import outcome, verify_code

FIXTURES = os.path.join("config", "benchmark_fixtures.yaml")
NUM_RE = re.compile(r"(?<![\w.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![\w])")
TOL = 0.01
SCALES = (1.0, 1e-3, 1e-6, 1e3, 1e6, 100.0, 0.01)   # unit and percent rewrites of the same value
MAX_POOL = 300
SQL_TOOLS = ("SELECT tool_name, tool_success, tool_args_json, tool_result_json, fixture_version "
             "FROM orchestration_events WHERE run_id = ? AND event_type = 'tool_call' ORDER BY start_time_ns")
SQL_LAST = ("SELECT response FROM llm_interactions WHERE run_id = ? AND response IS NOT NULL "
            "AND TRIM(response) != '' ORDER BY interaction_id DESC LIMIT 1")


def frozen_version(path: Optional[str] = None) -> Optional[str]:
    """fixture_version of config/benchmark_fixtures.yaml, or None when not frozen."""
    p = path or FIXTURES
    if not os.path.exists(p):
        return None
    for line in open(p):
        if line.startswith("fixture_version:"):
            return line.split(":", 1)[1].strip()
    return None


def numbers(text: Any) -> List[float]:
    """Numbers in a text or in any JSON value (commas as thousands separators)."""
    if text is None:
        return []
    if not isinstance(text, str):
        text = json.dumps(text)
    out = []
    for m in NUM_RE.findall(text):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= TOL * max(abs(b), 1e-12) or abs(a - b) < 1e-9


def matches(x: float, v: float) -> bool:
    """x states v, allowing unit and percent rewrites and the rounding x shows."""
    for s in SCALES:
        t = v * s
        if _close(x, t):
            return True
        dec = len(repr(x).split(".")[1]) if "." in repr(x) and not repr(x).endswith(".0") else 0
        if dec <= 3 and abs(x - round(t, dec)) < 10 ** (-dec) / 2 + 1e-12:
            return True
    return False


def cited(x: float) -> bool:
    """A number that must be grounded: not an integer 10 or less, not a year."""
    if float(x).is_integer() and (abs(x) <= 10 or 1900 <= x <= 2100):
        return False
    return True


def grounded(x: float, pool: List[float]) -> bool:
    """x equals a pool value, or sum, mean, difference or ratio of two pool values."""
    if any(matches(x, v) for v in pool):
        return True
    for a, b in itertools.combinations(pool, 2):
        for v in (a + b, (a + b) / 2, a - b, b - a, a / b if b else None, b / a if a else None):
            if v is not None and matches(x, v):
                return True
    return False


def _json(s):
    try:
        return json.loads(s) if isinstance(s, str) else s
    except (TypeError, ValueError):
        return s


def _calls(con, run_id) -> List[Dict[str, Any]]:
    return [{"tool": r[0], "ok": r[1], "args": _json(r[2]) or {}, "result": _json(r[3]), "fv": r[4]}
            for r in con.execute(SQL_TOOLS, (run_id,)).fetchall()]


def _arg(args, *names):
    for n in names:
        if isinstance(args, dict) and args.get(n) not in (None, ""):
            return args[n]
    return None


def written(calls) -> Dict[str, str]:
    """filename -> content of every file_processor write or append (last content wins, appends join)."""
    files = {}
    for c in calls:
        if c["tool"] != "file_processor" or not c["ok"]:
            continue
        op = (_arg(c["args"], "operation", "op") or "").lower()
        name = _arg(c["args"], "filename", "path", "file", "file_path")
        body = _arg(c["args"], "content", "text", "data")
        if name and op in ("write", "append") and body is not None:
            files[str(name)] = (files.get(str(name), "") if op == "append" else "") + str(body)
    return files


def _missing_tools(calls, required) -> List[str]:
    ran = {c["tool"] for c in calls if c["ok"]}
    return [t for t in required or [] if t not in ran]


def _check_values_from(calls, spec, text) -> Tuple[bool, Dict[str, Any]]:
    res = [c["result"] for c in calls if c["tool"] == spec.get("tool", "api_query") and c["ok"]
           and (not spec.get("endpoint") or spec["endpoint"] in json.dumps(c["args"]))]
    if not res:
        return False, {"values_from": "no_stored_result"}
    r = res[-1]
    r = r.get("result", r) if isinstance(r, dict) else r
    got, miss = {}, []
    for k in spec["keys"]:
        v = r.get(k) if isinstance(r, dict) else None
        if v is None:
            got[k] = None
            continue
        ok = any(matches(x, float(v)) for x in numbers(text))
        got[k] = v
        if not ok:
            miss.append(k)
    return not miss, {"values": got, "missing_in_answer": miss}


def _check_code_file(files, spec, completed) -> Tuple[bool, Dict[str, Any]]:
    cands = [n for n in files if n.endswith(spec.get("suffix", ".py"))]
    pref = [n for n in cands if n == spec.get("name")]
    name = (pref or cands or [None])[0]
    if name is None:
        return False, {"code_file": "not_written"}
    text = "```python\n%s\n```" % files[name]
    per = {}
    for fn, cases in spec["functions"].items():
        o = verify_code(text, {"type": "code_exec", "entry": fn, "cases": cases}, completed)
        if o["verifier_failure"]:
            return None, {"code_file": name, "function": fn, "verifier_failure": o["how"]}
        per[fn] = o["verified_correct"]
    return all(per.values()), {"code_file": name, "functions": per}


def _unground(nums, pool):
    pool = pool[:MAX_POOL]
    return [x for x in nums if cited(x) and not grounded(x, pool)]


def verify(con, g: Dict[str, Any], rule: Dict[str, Any], fixtures_path: Optional[str] = None) -> Dict[str, Any]:
    """Outcome of one goal's winning (or last) attempt by fixture_check or grounded_check."""
    if g.get("workflow_type") == "linear":
        return dict(outcome(1, None, how="not_applicable_linear"), completed=None, verified_correct=None)
    run_id = g.get("winning_run_id")
    completed = 1 if run_id is not None else 0
    if not completed:
        return outcome(0, 0, how="not_completed")
    calls = _calls(con, run_id)
    frozen = frozen_version(fixtures_path)
    fvs = sorted({c["fv"] for c in calls if c["fv"]})
    if frozen is None or not calls or fvs != [frozen]:
        return outcome(completed, None, vfail=1, how="pre_snapshot", fixture_versions=fvs, frozen=frozen)
    r = con.execute(SQL_LAST, (run_id,)).fetchone()
    answer = r[0] if r else ""
    files = written(calls)
    ev = {"tool_calls": len(calls), "files": sorted(files)}
    miss = _missing_tools(calls, rule.get("required"))
    if miss:
        return outcome(completed, 0, how=rule["type"], missing_tools=miss, **ev)
    if rule["type"] == "grounded_check":
        nonempty = {n: t for n, t in files.items() if t.strip()}
        if not nonempty:
            return outcome(completed, 0, how="grounded_check", file="not_written", **ev)
        pool = [x for c in calls if c["ok"] and c["tool"] != "file_processor" for x in numbers(c["result"])]
        text = "\n".join(nonempty.values()) + "\n" + (answer or "")
        cites = [x for x in numbers(text) if cited(x)]
        bad = _unground(cites, pool)
        return outcome(completed, int(not bad), how="grounded_check", note="grounding, not quality",
                       cited=len(cites), ungrounded=bad[:20], pool=len(pool), **ev)
    checks = {}
    if rule.get("distinct_endpoints"):
        eps = {str(_arg(c["args"], "endpoint")) for c in calls if c["tool"] == "api_query" and c["ok"]}
        checks["distinct_endpoints"] = (len(eps) >= rule["distinct_endpoints"], {"endpoints": sorted(eps)})
    if rule.get("values_from"):
        for i, spec in enumerate(rule["values_from"] if isinstance(rule["values_from"], list) else [rule["values_from"]]):
            checks["values_from_%d" % i] = _check_values_from(calls, spec, answer)
    if rule.get("file_values"):
        fv = rule["file_values"]
        text = "\n".join(files.values()) + "\n" + (answer or "")
        found = [v for v in fv["values"] if any(matches(x, v) for x in numbers(text))]
        checks["file_values"] = (len(found) >= fv.get("min", len(fv["values"])), {"found": found})
    if rule.get("files"):
        absent = [n for n in rule["files"] if not files.get(n, "").strip()]
        checks["files"] = (not absent, {"absent": absent})
    if rule.get("code_file"):
        checks["code_file"] = _check_code_file(files, rule["code_file"], completed)
    if rule.get("derived_file"):
        d = rule["derived_file"]
        src, tgt = files.get(d["source"], ""), files.get(d["target"], "")
        bad = _unground([x for x in numbers(tgt) if cited(x)], numbers(src)) if src and tgt else None
        checks["derived_file"] = (bad == [], {"ungrounded": (bad or [])[:20] if bad is not None else "file_missing"})
    if rule.get("step_count"):
        n = len(calls)
        checks["step_count"] = (re.search(r"(?<!\d)%d(?!\d)" % n, answer or "") is not None, {"tool_calls": n})
    if any(v[0] is None for v in checks.values()):
        return outcome(completed, None, vfail=1, how="fixture_check_verifier", checks={k: v[1] for k, v in checks.items()}, **ev)
    ok = all(v[0] for v in checks.values())
    return outcome(completed, int(ok), how="fixture_check",
                   checks={k: dict(v[1], passed=bool(v[0])) for k, v in checks.items()}, **ev)
