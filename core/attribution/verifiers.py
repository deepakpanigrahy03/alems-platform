"""
core/attribution/verifiers.py: verified outcome per goal attempt (SPEC 46.18b).

Each verifier returns an Outcome with four separate facts (completed, verified_correct,
infra_failure, verifier_failure), a version and JSON evidence. Rules:
  completed = 0 implies verified_correct = 0; only infra_failure or verifier_failure give
  verified_correct NULL. A verifier never raises; its own problems become verifier_failure.

Verifiers here: bfcl_state (upstream BFCL checker through the plugin scorer entry point) and
code_exec (hidden cases in an isolated, resource limited subprocess). fixture_check follows in
46.18c with the frozen snapshot. Python 3.9 compatible.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

VERSION = "verifiers_v1"
TRUNC_BYTES = 4096  # per stored tool argument or result JSON


# ---------------------------------------------------------------------------
# Capture helpers used by agentic.py at every tool call
# ---------------------------------------------------------------------------

def trunc_json(obj: Any) -> Optional[str]:
    """JSON of obj, cut to 4 KB; a cut value is wrapped as {truncated, head} so it stays valid JSON."""
    if obj is None:
        return None
    try:
        s = json.dumps(obj, default=str, sort_keys=True)
    except Exception:
        s = json.dumps(str(obj))
    if len(s.encode()) <= TRUNC_BYTES:
        return s
    return json.dumps({"truncated": True, "bytes": len(s.encode()), "head": s[:TRUNC_BYTES - 100]})


def fixture_version() -> str:
    """Fixture set that served this call: ALEMS_FIXTURE_VERSION (set by the frozen stub), else 'live'."""
    return os.environ.get("ALEMS_FIXTURE_VERSION") or "live"


# ---------------------------------------------------------------------------
# Outcome
# ---------------------------------------------------------------------------

def outcome(completed, correct, infra=0, vfail=0, how="", **evidence) -> Dict[str, Any]:
    """Build the outcome dict, enforcing the completed and NULL rules."""
    if infra or vfail:
        correct = None
    elif not completed:
        correct = 0
    ev = dict(evidence, how=how)
    return {"completed": completed, "verified_correct": correct, "infra_failure": int(bool(infra)),
            "verifier_failure": int(bool(vfail)), "verifier_version": VERSION,
            "verifier_evidence": json.dumps(ev, default=str), "how": how}


# ---------------------------------------------------------------------------
# bfcl_state
# ---------------------------------------------------------------------------

def _entry_point(group: str, name: str):
    """Load a plugin entry point (works on Python 3.9 and later)."""
    from importlib import metadata
    eps = metadata.entry_points()
    items = eps.select(group=group) if hasattr(eps, "select") else eps.get(group, [])
    for ep in items:
        if ep.name == name:
            return ep.load()
    return None


def _annotation_payload(con, span_id, annotation_type) -> Optional[str]:
    """Latest payload of one annotation type on a span; the payload column is found by name."""
    cols = [r[1] for r in con.execute("PRAGMA table_info(span_annotations)")]
    pcol = next((c for c in cols if "payload" in c), None) or next((c for c in cols if "value" in c), None)
    if not pcol or span_id is None:
        return None
    r = con.execute("SELECT %s FROM span_annotations WHERE span_id = ? AND annotation_type = ? "
                    "ORDER BY rowid DESC LIMIT 1" % pcol, (span_id, annotation_type)).fetchone()
    return r[0] if r else None


def verify_bfcl(con, attempt: Dict[str, Any], task_id: str, scorer=None) -> Dict[str, Any]:
    """Score the stored call list of one attempt with the plugin's upstream checker."""
    raw = _annotation_payload(con, attempt.get("span_id"), "raf.scorer_output")
    if raw is None:
        return outcome(attempt.get("completed"), None, vfail=1, how="no_scorer_output_stored")
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
        actual = payload.get("scorer_output") if isinstance(payload, dict) else raw
        scorer = scorer or _entry_point("alems.scorers", "bfcl_state")
        if scorer is None:
            return outcome(attempt.get("completed"), None, vfail=1, how="bfcl_plugin_missing")
        # 46.18c2e: A-LEMS ids are bfcl_<upstream id>; the scorer checks the upstream id in the stored output
        _uid = task_id[len("bfcl_"):] if (task_id or "").startswith("bfcl_") else task_id
        score, conf, reason = (scorer() if isinstance(scorer, type) else scorer).score(actual, _uid)
    except Exception as exc:
        return outcome(attempt.get("completed"), None, vfail=1, how="bfcl_error:%s" % type(exc).__name__)
    if conf == 0.0:
        return outcome(attempt.get("completed"), None, vfail=1, how="bfcl_" + str(reason)[:120])
    return outcome(attempt.get("completed"), int(score == 1.0), how="bfcl_state", reason=reason)


# ---------------------------------------------------------------------------
# code_exec (and code_or_formula)
# ---------------------------------------------------------------------------

CODE_RE = re.compile(r"```(?:python|py)?[ \t]*\n(.*?)```", re.S)
DEF_RE = re.compile(r"^\s*def\s+([A-Za-z_]\w*)\s*\(", re.M)

BLOCK_NET = ("import socket as _s\n"
             "def _deny(*a, **k):\n    raise OSError('network disabled by verifier')\n"
             "_s.socket.connect = _deny\n_s.create_connection = _deny\n")

# The child returns one result per case: {"v": value} or {"exc": exception class name}.
HARNESS = """
import json, sys, copy
_out = []
for _a in json.loads(sys.argv[1]):
    _args = copy.deepcopy(_a)
    try:
        try:
            _v = %s(*_args)
        except TypeError:
            if not (%r and _args and isinstance(_args[0], list)):
                raise
            _v = %s(_args[0], 0, len(_args[0]) - 1)   # in place (arr, low, high) signature
        if _v is None and %r and _args and isinstance(_args[0], list):
            _v = _args[0]                       # sorted in place
        _out.append({"v": _v})
    except BaseException as _e:
        _out.append({"exc": type(_e).__name__})
print(json.dumps(_out, default=repr))
"""


def _normalize(code: str) -> str:
    """Strip markdown quote markers and common indentation, so formatting is never scored as code."""
    lines = code.splitlines()
    body = [l for l in lines if l.strip()]
    if body and all(l.lstrip().startswith(">") for l in body):
        lines = [re.sub(r"^\s*>\s?", "", l) for l in lines]
    return textwrap.dedent("\n".join(lines)).strip("\n") + "\n"


def _literal(node) -> bool:
    """True when the expression is a literal (numbers, strings, and lists, tuples, dicts or sets of them)."""
    try:
        ast.literal_eval(node)
        return True
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False


def _defs_only(code: str) -> str:
    """Top level imports, functions and non test classes of parseable code; test calls, asserts and main blocks dropped."""
    tree = ast.parse(code)
    keep = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef)):
            keep.append(node)
        elif isinstance(node, ast.ClassDef) and not any("TestCase" in ast.unparse(b) for b in node.bases):
            keep.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and _literal(node.value):
            keep.append(node)                   # literal constants only (CUTOFF = 10); a formula line is not code to run
    return "\n\n".join(ast.unparse(n) for n in keep) + "\n"


def _top_funcs(code: str):
    """Names of top level functions that are not tests."""
    return [n.name for n in ast.parse(code).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("test")]


def _extract(text: str, names, question=None) -> Optional[tuple]:
    """
    (program, function name, note). Blocks that do not parse are skipped (a cut off answer);
    definitions of all parseable blocks are merged, the chosen block last so its definitions win.
    The function is a named one if present, else the last non test function of the last block
    that has one. note is 'truncated' when no block parses.
    """
    from core.attribution import code_blocks as _cb                  # 46.34
    _quoted = _cb.question_functions(question)
    names = [names] if isinstance(names, str) else list(names or [])
    raw = [_normalize(b) for b in CODE_RE.findall(text or "")]
    if not raw and "def " in (text or ""):
        raw = [_normalize(text[text.find("def "):])]
    good = []
    for b in raw:
        try:
            good.append(_defs_only(b))
        except SyntaxError:
            continue
    if not good:
        return (None, None, "truncated") if raw else None
    pick = None
    for i in range(len(good)):                 # 46.30: first block defining the asked function
        funcs = _top_funcs(good[i])
        hit = next((n for n in names if n in funcs
                    and not _cb.quotes_question(good[i], n, _quoted)), None)   # 46.34: skip quotes
        if hit:
            pick = (i, hit)
            break
    if pick is None:
        for i in range(len(good) - 1, -1, -1):
            funcs = _top_funcs(good[i])
            if funcs:
                pick = (i, funcs[-1])           # helpers come first; the answer is usually last
                break
    if pick is None:
        return None
    i, name = pick
    program = "\n".join(good[:i] + good[i + 1:] + [good[i]])
    return program, name, ""


def _match(got: Dict[str, Any], want: Any) -> bool:
    """One case result against its expectation: a value, {"raises": name} or {"any_of": [...]}."""
    if isinstance(want, dict) and "any_of" in want:
        return any(_match(got, w) for w in want["any_of"])
    if isinstance(want, dict) and "raises" in want:
        return got.get("exc") == want["raises"]
    if "exc" in got:
        return False
    v = got.get("v")
    if isinstance(v, float) or isinstance(want, float):
        try:
            return abs(float(v) - float(want)) <= 1e-9 * max(1.0, abs(float(want)))
        except (TypeError, ValueError):
            return False
    return v == want


def _limits(cpu_s: int, mem_mb: int):
    """preexec function setting RLIMIT_CPU and RLIMIT_AS in the child."""
    def apply():
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb << 20, mem_mb << 20))
    return apply


def _isolation():
    """unshare_net when user namespaces work here, else proxy_off_socket_block."""
    u = shutil.which("unshare")
    if u:
        try:
            if subprocess.run([u, "-rn", "true"], capture_output=True, timeout=5).returncode == 0:
                return "unshare_net", [u, "-rn"]
        except Exception:
            pass
    return "proxy_off_socket_block", []


def _run_cases(code: str, name: str, rule: Dict[str, Any]):
    """(results or None, isolation method, stderr tail) for the rule's argument lists."""
    method, prefix = _isolation()
    ip = bool(rule.get("inplace_ok"))
    prog = BLOCK_NET + code + HARNESS % (name, ip, name, ip)
    env = {k: val for k, val in os.environ.items() if "proxy" not in k.lower()}
    args = [c[0] for c in rule["cases"]]
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "t.py")
        with open(f, "w") as fh:
            fh.write(prog)
        try:
            p = subprocess.run(prefix + [sys.executable, "-I", f, json.dumps(args)], cwd=d, env=env,
                               capture_output=True, timeout=rule.get("timeout_s", 10),
                               preexec_fn=_limits(rule.get("cpu_s", 10), rule.get("mem_mb", 256)))
        except subprocess.TimeoutExpired:
            return None, method, "timeout"
    try:
        return json.loads(p.stdout.decode().strip().splitlines()[-1]), method, ""
    except Exception:
        return None, method, p.stderr.decode(errors="replace")[-300:]


def _formula_hit(text: str, formula: str) -> bool:
    """True when the formula appears in the text, ignoring spaces."""
    return re.sub(r"\s+", "", formula) in re.sub(r"\s+", "", text or "")


def verify_code(text: Optional[str], rule: Dict[str, Any], completed=1, question=None) -> Dict[str, Any]:
    """
    Run the answer's function on hidden cases. Pass when every case matches its expectation,
    or every case matches the alternative expectations (alt) when the rule allows a second
    convention. A crash of the candidate is a wrong answer; only the verifier's own failure
    is verifier_failure. code_or_formula also passes on the stated formula when no code is given.
    """
    if not completed:
        return outcome(0, 0, how="not_completed")
    try:
        found = _extract(text, rule.get("entry"), question)              # 46.34
        if found and found[0] is None:
            # every code block is cut off: the delivered answer cannot run
            return outcome(1, 0, how="candidate_crash", reason="truncated")
        if not found:
            if rule.get("formula") and _formula_hit(text, rule["formula"]):
                return outcome(1, 1, how="formula_stated", formula=rule["formula"])
            return outcome(1, 0, how="no_code")
        code, name, _note = found
        res, method, err = _run_cases(code, name, rule)
        if res is None:
            # the candidate program did not run (syntax error, crash, timeout): wrong answer
            return outcome(1, 0, how="candidate_crash", isolation=method, function=name, stderr=err)
        want = [c[1] for c in rule["cases"]]
        ok = all(_match(g, w) for g, w in zip(res, want))
        alt = rule.get("alt")
        if not ok and alt:
            ok = all(_match(g, w) for g, w in zip(res, alt))
        ev = dict(isolation=method, function=name, cases_passed=sum(_match(g, w) for g, w in zip(res, want)),
                  cases=len(want))
        for label, idx in (rule.get("record") or {}).items():
            ev[label] = res[idx]             # e.g. behaviour on the empty list
        return outcome(1, int(ok), how="code_exec", **ev)
    except Exception as exc:
        return outcome(completed, None, vfail=1, how="verifier_error:%s" % type(exc).__name__)


# ---------------------------------------------------------------------------
# output_quality: one judgment row per verified attempt, through the extension's own persist
# (the same path as the live scorer and scripts/etl/back_score.py; no second write path)
# ---------------------------------------------------------------------------

def _extension_factory():
    """The output_quality extension instance; None when it cannot be loaded (logged)."""
    try:
        from extensions.output_quality.extension import OutputQualityExtension
        return OutputQualityExtension()
    except Exception as exc:
        logger.warning("verifiers: output_quality extension not available: %s", exc)
        return None


def computation_for(o: Dict[str, Any], task_id: str, judge_method: str, expected: Any, actual: Any,
                    task_category: Optional[str] = None):
    """
    JudgmentComputation for one verifier outcome. Fields are filled by name from the dataclass,
    so the call keeps working if the dataclass gains optional fields.
    """
    import dataclasses
    from core.execution.judgment_types import JudgmentComputation, JudgmentResult
    score = None if o["verified_correct"] is None else float(o["verified_correct"])
    res = JudgmentResult(normalized_score=score, pass_fail=o["verified_correct"],
                         score_method="needs_review" if o["verified_correct"] is None else "back_scored",
                         n_judges_used=0 if o["verified_correct"] is None else 1)
    vals = {"result": res, "task_id": task_id, "task_category": task_category, "metric_type": "binary",
            "judge_method": judge_method, "raw_score": score,
            # no judge row without a score: output_quality_judges.judge_score is NOT NULL; the
            # needs_review row and its evidence already say why there is no verdict
            "per_judge": [] if score is None else [(judge_method, "verifier", score, 1.0, o["how"])],
            "energy_uj_at_judgment": None, "expected_output": json.dumps(expected, default=str),
            "actual_output": o["verifier_evidence"], "scorer_version": VERSION, "scorer_config_hash": None}
    names = [f.name for f in dataclasses.fields(JudgmentComputation)]
    return JudgmentComputation(**{k: vals.get(k) for k in names})


def persist_quality(con, row: Dict[str, Any], ext=None) -> Optional[int]:
    """Write the verifier judgment of one planned rescore row; returns quality_id or None."""
    o = row.get("_outcome")
    if not o or row.get("attempt_id") is None:
        return None
    ext = ext or _extension_factory()
    if ext is None:
        return None
    try:
        rule = row.get("_rule") or {}
        expected = row.get("task_id") if rule.get("type") == "bfcl_state" else rule.get("cases")
        comp = computation_for(o, row.get("task_id"), rule.get("type", "verifier"), expected, None,
                               row.get("task_category"))
        return ext.persist(conn=con, attempt_id=row["attempt_id"], goal_id=row["goal_id"], computation=comp)
    except Exception as exc:
        logger.warning("verifiers: output_quality persist failed for attempt %s: %s", row.get("attempt_id"), exc)
        return None
