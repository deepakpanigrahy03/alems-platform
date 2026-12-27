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
  order           tools that must have run successfully in this order (other calls may sit between)
  min_calls       {tool: n}: at least n successful calls of that tool
  canonical       list of value checks recomputed on the frozen inputs (46.18b section 3: expected values are
                  computed by running the stored tool arguments against the snapshot, stub functions and
                  fixture files, never read from the run's tool replies). Each item:
                    source  stub:/metrics | stub:/energy_summary | stub:each_called | stub:/search |
                            db:stored (the run's own queries rerun on the snapshot) | db:sql (fixed SQL sets) |
                            calc:stored (the run's calculator expressions re-evaluated)
                    in      answer | file:<name> | answer_or_files (default answer)
                    min     how many recomputed values must appear (default 1); for db:sql each set is
                            one alternative definition and the answer must state all values of one set
                    kind    numbers (default) | terms (strings) | rows (at least min result rows have a
                            value present) | mean (a column mean of the db:stored result)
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
    if frozen is None or (calls and fvs != [frozen]):   # 46.28: C, no calls is judged by the rule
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
        text = files.get(fv["file"], "") if fv.get("file") else "\n".join(files.values()) + "\n" + (answer or "")
        nums = numbers(text)
        found = [v for v in fv["values"] if any(matches(x, v) for x in nums)]
        present = [v for v in fv.get("absent", []) if any(matches(x, v) for x in nums)]
        checks["file_values"] = (bool(text.strip()) and len(found) >= fv.get("min", len(fv["values"])) and not present,
                                 {"file": fv.get("file"), "found": found, "must_be_absent_but_present": present})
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
    if rule.get("order"):
        seq = [c["tool"] for c in calls if c["ok"]]
        it = iter(seq)
        checks["order"] = (all(t in it for t in rule["order"]), {"ran": seq})
    for tool, n in (rule.get("min_calls") or {}).items():
        k = sum(1 for c in calls if c["ok"] and c["tool"] == tool)
        checks["min_calls_" + tool] = (k >= n, {"calls": k})
    for i, spec in enumerate(rule.get("canonical") or []):
        checks["canonical_%d_%s" % (i, spec["source"])] = canonical_check(spec, calls, files, answer, fixtures_path)
    if any(v[0] is None for v in checks.values()):
        return outcome(completed, None, vfail=1, how="fixture_check_verifier", checks={k: v[1] for k, v in checks.items()}, **ev)
    ok = all(v[0] for v in checks.values())
    return outcome(completed, int(ok), how="fixture_check", mode=rule.get("mode", "strict"),   # 46.18c3d
                   checks={k: dict(v[1], passed=bool(v[0])) for k, v in checks.items()}, **ev)


# ---------------------------------------------------------------------------
# 46.18c3b: canonical values recomputed on the frozen inputs
# ---------------------------------------------------------------------------

def snapshot_path(path: Optional[str] = None) -> Optional[str]:
    """Snapshot path of config/benchmark_fixtures.yaml."""
    import yaml
    p = path or FIXTURES
    if not os.path.exists(p):
        return None
    return ((yaml.safe_load(open(p)) or {}).get("snapshot") or {}).get("path")


def _snap(fixtures_path):
    import sqlite3
    sp = snapshot_path(fixtures_path)
    if not sp or not os.path.exists(os.path.expanduser(sp)):
        raise RuntimeError("snapshot missing")
    return sqlite3.connect("file:%s?mode=ro" % os.path.expanduser(sp), uri=True), os.path.expanduser(sp)


def _stub(endpoint, query, snap_file):
    """Stub response recomputed by the stub's own functions on the snapshot."""
    import importlib as _il   # 46.18c3d: resolve through sys.modules (same module in production)
    st = _il.import_module("core.execution.tools.stub_server")
    old = os.environ.get("ALEMS_STUB_SNAPSHOT")
    os.environ["ALEMS_STUB_SNAPSHOT"] = snap_file
    try:
        if endpoint.startswith("/metrics"):
            return st._get_metrics()
        if endpoint.startswith("/energy_summary"):
            return st._get_energy_summary()
        if endpoint.startswith("/search"):
            return st._query_experiments(query or "")
        raise RuntimeError("unknown endpoint %s" % endpoint)
    finally:
        if old is None:
            os.environ.pop("ALEMS_STUB_SNAPSHOT", None)
        else:
            os.environ["ALEMS_STUB_SNAPSHOT"] = old


def _rows(con, sql):
    cur = con.execute("SELECT * FROM (%s) LIMIT 100" % sql.strip().rstrip(";"))
    return [list(r) for r in cur.fetchall()]


def _terms(obj) -> List[str]:
    """String values of a JSON response, longer than 3 characters, without numbers only strings."""
    out = []
    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str) and len(o) > 3 and not NUM_RE.fullmatch(o.strip()):
            out.append(o)
    walk(obj)
    return out


_SAFE = re.compile(r"^[\d\s.+\-*/()eE,%]+$")


def _calc(expr):
    if not isinstance(expr, str) or not _SAFE.match(expr):
        return None
    try:
        return float(eval(expr.replace(",", "").replace("%", "/100"), {"__builtins__": {}}, {}))
    except Exception:
        return None


def _target(spec, files, answer):
    where = spec.get("in", "answer")
    if where == "answer":
        return answer or ""
    if where.startswith("file:"):
        return files.get(where[5:], "")
    return "\n".join(files.values()) + "\n" + (answer or "")


def _present_num(v, nums):
    try:
        return any(matches(x, float(v)) for x in nums)
    except (TypeError, ValueError):
        return False


def canonical_check(spec, calls, files, answer, fixtures_path=None) -> Tuple[Optional[bool], Dict[str, Any]]:
    """(passed, evidence) of one canonical value check; passed None when the verifier cannot decide."""
    src, kind, need = spec["source"], spec.get("kind", "numbers"), spec.get("min", 1)
    text = _target(spec, files, answer)
    nums = numbers(text)
    try:
        con, snap_file = _snap(fixtures_path)
    except Exception as exc:
        return None, {"error": str(exc)}
    try:
        if src.startswith("stub:"):
            ep = src[5:]
            if ep == "each_called":
                eps = sorted({str(_arg(c["args"], "endpoint")) for c in calls if c["tool"] == "api_query" and c["ok"]})
                per = {}
                for e in eps:
                    vals = [x for x in numbers(_stub(e, None, snap_file)) if cited(x)]
                    per[e] = [v for v in vals if _present_num(v, nums)][:5]
                return all(per.values()) and len(per) > 0, {"per_endpoint_found": per}
            if ep == "/search":
                q = [_arg(c["args"], "query") for c in calls if c["tool"] == "web_search" and c["ok"]]
                resp = _stub("/search", q[-1] if q else "", snap_file)
                if isinstance(resp, list) and all(isinstance(x, dict) and x.get("title") == "No results" for x in resp):
                    resp = []          # the stub's placeholder carries no terms to cite
                low = text.lower()
                found = sorted({t for t in _terms(resp) if t.lower() in low})
                return len(found) >= need, {"query": q[-1] if q else None, "terms_found": found[:10]}
            resp = _stub(ep, None, snap_file)
            keys = spec.get("keys")
            vals = {k: resp.get(k) for k in keys} if keys and isinstance(resp, dict) else \
                {str(i): v for i, v in enumerate(x for x in numbers(resp) if cited(x))}
            found = [k for k, v in vals.items() if v is not None and _present_num(v, nums)]
            return len(found) >= (len(keys) if keys and "min" not in spec else need), {"expected": vals, "found": found}
        if src == "db:stored":
            qs = [_arg(c["args"], "query") for c in calls if c["tool"] == "database_query" and c["ok"]]
            rows = [r for q in qs if q for r in _rows(con, q)]
            if kind == "rows":
                hit = [r for r in rows if any(_present_num(v, nums) for v in r if isinstance(v, (int, float)) and cited(v))]
                return len(hit) >= min(need, len(rows)) and len(rows) > 0, {"rows": len(rows), "rows_present": len(hit)}
            if kind == "mean":
                cols = list(zip(*rows)) if rows else []
                means = [sum(c) / len(c) for c in cols if c and all(isinstance(v, (int, float)) for v in c)]
                found = [m for m in means if _present_num(m, nums)]
                return bool(found), {"column_means": means[:10], "found": found}
            vals = [v for r in rows for v in r if isinstance(v, (int, float)) and cited(v)]
            found = sorted({v for v in vals if _present_num(v, nums)})
            return len(found) >= need, {"queries": len(qs), "found": found[:10]}
        if src == "db:sql":
            tried = []
            for alt in spec["sets"]:
                rows = _rows(con, alt["sql"])
                if kind == "terms":
                    want = [str(r[0]) for r in rows[:alt.get("top", len(rows))]]
                    ok = all(w.lower() in text.lower() for w in want) and bool(want)
                else:
                    want = [r[alt.get("col", 1)] for r in rows[:alt.get("top", len(rows))]]
                    ok = all(_present_num(w, nums) for w in want) and bool(want)
                tried.append({"name": alt["name"], "expected": want[:5], "passed": ok})
                if ok:
                    return True, {"matched": alt["name"], "tried": tried}
            return False, {"tried": tried}
        if src == "calc:stored":
            vals = [_calc(_arg(c["args"], "expression")) for c in calls if c["tool"] == "calculator" and c["ok"]]
            vals = [v for v in vals if v is not None]
            found = [v for v in vals if _present_num(v, nums)]
            return bool(found) if vals else False, {"computed": vals[:5], "found": found}
        return None, {"error": "unknown source %s" % src}
    except Exception as exc:
        return None, {"error": "%s: %s" % (type(exc).__name__, exc)}
    finally:
        con.close()
