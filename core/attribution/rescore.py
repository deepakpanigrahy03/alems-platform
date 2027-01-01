"""
core/attribution/rescore.py: score stored answers and assess goal success after the run.

Author: Deepak Panigrahy
Date: 2026-12-04
Version: 1.0.0

Port of the ICPE rescore method (paper1 pipeline rescore.py, scorer answer_extract.py):
deterministic rules per task in config/rescore_rules.json (contains, contains_all,
contains_any, numeric, all_numbers, mcq_letter, unit_tests, prompt_reqs, tools_ok,
unknown) and pattern rules for distinct benchmark questions (gsm8k_d_, mmlu_d_,
humaneval_d_). CPU only, no model. The scored text is the last non empty response of
the goal's winning run. A goal that did not complete is not scored here: its success
is 0 under any criterion. A run shared by more than one goal is ambiguous: NULL.
The result goes to the winning attempt (pass_fail, normalized_score) and the goal is
then assessed under the criterion (core/attribution/success_assessment.py), with
assessed_by = rescore:v1:<scorer version>. An LLM judge for open tasks without a rule
is a later step (one fixed model, never judging its own answers).
"""

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, Optional, Tuple

RESCORE_VERSION = "v1"
NUM_RE = re.compile(r"-?\d[\d,]*\.?\d*")
OPTION_RE = re.compile(r"(?:^|[\s\n])\(?([A-E])[\).:]\s")
CODE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S)
MCQ_PATS = [
    (re.compile(r"(?:answer|choice|option)[^A-Za-z0-9]{0,25}\**\s*\(?([ABCD])\b", re.I), None),
    (re.compile(r"\*\*\(?([ABCD])[\.\)]"), None),
    (re.compile(r"\b([ABCD])\b"), 200),
]
SCRIPTS = {"latin": r"[A-Za-z]", "deva": r"[ऀ-ॿ]", "tamil": r"[஀-௿]"}
SQL_TOOLS = ("SELECT oe.tool_name, MAX(oe.tool_success) FROM orchestration_events oe "
             "WHERE oe.run_id = ? AND oe.event_type = 'tool_call' GROUP BY oe.tool_name")
SQL_LAST = ("SELECT li.response FROM llm_interactions li WHERE li.run_id = ? AND li.response IS NOT NULL "
            "AND TRIM(li.response) != '' ORDER BY li.interaction_id DESC LIMIT 1")


def provenance(repo, rules_path):
    """46.34: commit and content hashes of every file that decides a verdict."""
    import hashlib
    def h(path):
        try:
            with open(path, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()[:12]
        except OSError:
            return "none"
    try:
        commit = subprocess.check_output(["git", "-C", repo, "rev-parse", "--short=12", "HEAD"],
                                         stderr=subprocess.DEVNULL).decode().strip()
        dirty = subprocess.call(["git", "-C", repo, "diff", "--quiet", "HEAD"], stderr=subprocess.DEVNULL) != 0
    except Exception:
        commit, dirty = "unknown", False
    a = os.path.join(repo, "core", "attribution")
    return "c=%s%s,rules=%s,verifiers=%s,rescore=%s,extract=%s,blocks=%s" % (
        commit, "+dirty" if dirty else "", h(rules_path), h(os.path.join(a, "verifiers.py")),
        h(os.path.join(a, "rescore.py")), h(os.path.join(repo, "core", "execution", "scorers", "answer_extract.py")),
        h(os.path.join(a, "code_blocks.py")))


def load_scorer(repo):
    # type: (str) -> Tuple[Any, str]
    """answer_extract.py loaded by file (the scorers package pulls tool dependencies) and its last commit."""
    path = os.path.join(repo, "core", "execution", "scorers", "answer_extract.py")
    spec = importlib.util.spec_from_file_location("answer_extract", path)
    ax = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ax)
    try:
        ver = subprocess.check_output(["git", "-C", repo, "log", "-1", "--format=%h", "--",
                                       "core/execution/scorers/answer_extract.py"],
                                      stderr=subprocess.DEVNULL).decode().strip() or "unknown"
    except Exception:
        ver = "unknown"                       # no git (installed copy): the version is unknown, said so
    return ax, ver


class Benchmarks:
    """Expected answers and tests from the cached datasets (offline, no download)."""

    HF = {"gsm8k": ("gsm8k", "main"), "mmlu": ("cais/mmlu", "all"), "humaneval": ("openai_humaneval", None)}

    def __init__(self, cache_dir):
        self.cache_dir = cache_dir
        self._ds = {}  # type: Dict[str, Any]

    def row(self, dataset, sample_id):
        """One dataset row by sample id."""
        if dataset not in self._ds:
            os.environ.setdefault("HF_DATASETS_OFFLINE", "1")
            from datasets import load_dataset
            name, conf = self.HF[dataset]
            self._ds[dataset] = load_dataset(name, conf, split="test", cache_dir=self.cache_dir)
        return self._ds[dataset][int(sample_id)]

    def expected(self, dataset, sample_id):
        """Expected answer of a numeric or multiple choice dataset row."""
        r = self.row(dataset, sample_id)
        if dataset == "gsm8k":
            return r["answer"].split("####")[-1].strip().replace(",", "")
        return "ABCD"[int(r["answer"])] if dataset == "mmlu" else None


def rule_for(task_id, rules):
    # type: (str, Dict[str, Any]) -> Optional[Dict[str, Any]]
    """The task's rule, else a pattern rule by prefix (sample id from the task id), else None."""
    if task_id in rules and not task_id.startswith("_"):
        return rules[task_id]
    for prefix, rule in rules.get("_patterns", {}).items():
        if task_id.startswith(prefix):
            return dict(rule, sample_id=int(task_id[len(prefix):]))
    return None


def is_option_list(text):
    """True when the answer lists two or more lettered options instead of committing to one."""
    return len(set(OPTION_RE.findall(text or ""))) >= 2


def score_tools(con, run_id, rule):
    """Tool goals: every required tool ran and succeeded."""
    ok = {name: s for name, s in con.execute(SQL_TOOLS, (run_id,))}
    missing = [t for t in rule["required"] if ok.get(t) != 1]
    return (0, "tools_missing:" + "+".join(missing)) if missing else (1, "tools_ok")


def score_mcq(text, expected):
    """Committed letter: an answer phrase, else the last bold letter, else the last letter near the end."""
    for pat, tail in MCQ_PATS:
        found = pat.findall(text[-tail:] if tail else text)
        if found:
            got = found[-1].upper()
            return int(got == expected), "mcq_letter:" + got
    return 0, "mcq_no_letter"


def score_unit_tests(text, row, timeout=10):
    """HumanEval: last code block plus the dataset test in an isolated subprocess with a time limit."""
    blocks = CODE_RE.findall(text)
    code = first_defining_block(blocks, row["entry_point"], row.get("prompt"))   # 46.30, 46.34
    if code is None:
        code = blocks[-1] if blocks else (text[text.find("def "):] if "def " in text else "")
    if not code.strip():
        return 0, "no_code"
    prog = "%s\n%s\n\n%s\n\ncheck(%s)\n" % (row["prompt"], code, row["test"], row["entry_point"])
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "t.py")
        with open(f, "w") as fh:
            fh.write(prog)
        try:
            r = subprocess.run([sys.executable, "-I", f], cwd=d, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 0, "tests_timeout"
    if r.returncode == 0:
        return 1, "tests_pass"
    last = (r.stderr.decode(errors="replace").strip().splitlines() or ["error"])[-1]
    return 0, "tests_fail:" + last.split(":")[0][:40]


FINAL_RE = re.compile(r"final\s+answer", re.I)


def first_defining_block(blocks, name, question=None):
    """46.30: the first code block that parses and defines function `name` at top level, else None."""
    import ast
    import textwrap
    from core.attribution import code_blocks as _cb
    quoted = _cb.question_functions(question)
    for b in blocks:
        code = textwrap.dedent(b)
        try:
            tree = ast.parse(code)
        except SyntaxError:
            continue
        if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name for n in tree.body) \
                and not _cb.quotes_question(code, name, quoted):   # 46.34: a quote of the question is skipped
            return code
    return None


def _content_line(ln):
    """A line that states something: not empty, not a heading, rule or label ending with a colon."""
    s = ln.strip()
    if not s or s.startswith("#") or set(s) <= set("-*_= ") or s.rstrip("* ").endswith(":"):
        return False
    return re.search(r"[^\W\d_]", s) is not None


def stated_answer(text):
    """46.30: the text after the last 'final answer' (or the next content line), else the first content line."""
    if not text:
        return text
    lines = text.splitlines()
    hits = [i for i, ln in enumerate(lines) if FINAL_RE.search(ln)]
    if hits:
        i = hits[-1]
        rest = FINAL_RE.split(lines[i])[-1]
        if re.search(r"[^\W\d_]", rest):
            return rest
        for ln in lines[i + 1:]:
            if _content_line(ln):
                return ln
        return rest
    for ln in lines:
        if _content_line(ln):
            return ln
    return text


def _plain(text):
    """Text without markdown marks, headings and label lines ending with a colon."""
    lines = []
    for ln in text.splitlines():
        s = re.sub(r"^\s*(#+|[-*•]|\d+[.)])\s*", "", ln).replace("**", "").strip()
        if s and not s.endswith(":"):
            lines.append(s)
    return " ".join(lines)


def _term_hit(text, term):
    """Short upper case terms match as whole words; others as case insensitive substrings."""
    if term.isupper() and len(term) <= 3:
        return re.search(r"\b%s\b" % re.escape(term), text) is not None
    return term.lower() in text.lower()


def _count_check(rule, key, n):
    """None when n is inside rule[key] = [min, max] or the key is absent, else the failure reason."""
    if key in rule and not rule[key][0] <= n <= rule[key][1]:
        return "%s:%d" % (key, n)
    return None


def _counts(text, p):
    """Sentences, words and list items of an answer, as the prompt rules count them."""
    sentences = len([s for s in re.split(r"(?<=[.!?।])\s+", p) if len(s.split()) >= 3])
    words = len(re.findall(r"\w+", p))
    lines = [ln for ln in text.splitlines() if re.match(r"^\s*([-*•]|\d+[.)])\s+\S", ln)]
    items = len(lines) if lines else len([x for x in re.split(r"[,\n;]", p) if x.strip()])
    return {"sentences": sentences, "words": words, "items": items}


def score_prompt_reqs(text, rule):
    """Pass when the answer meets every requirement declared for its prompt."""
    p = _plain(text)
    for key, n in _counts(text, p).items():
        why = _count_check(rule, key, n)
        if why:
            return 0, why
    letters = len(re.findall(r"[^\W\d_]", text))
    for name, share in rule.get("script", {}).items():
        got = len(re.findall(SCRIPTS[name], text)) / max(letters, 1)
        if got < share:
            return 0, "script_%s:%.2f" % (name, got)
    for name in rule.get("scripts_present", []):
        if len(re.findall(SCRIPTS[name], text)) < 10:
            return 0, "script_missing:" + name
    if "terms" in rule:
        hits = sum(1 for g in rule["terms"] if any(_term_hit(text, x) for x in g))
        if hits < rule.get("terms_min", len(rule["terms"])):
            return 0, "terms:%d" % hits
    return 1, "prompt_reqs"


def _score_contains(ax, t, rule, text):
    """contains, contains_all, contains_any."""
    if rule.get("answer_scope") == "stated":    # 46.30: match the stated answer, not any mention
        text = stated_answer(text)
    if t == "contains":
        ok, how = ax.contains_answer(text, rule["expected"], rule.get("answer_set"))
        return int(ok), how
    if t == "contains_all":
        missing = [e for e in rule["expected"] if not ax.contains_answer(text, e)[0]]
        return (0, "contains_all_missing:" + "+".join(missing)) if missing else (1, "contains_all")
    for e in rule["expected"]:
        if ax.contains_answer(text, e)[0]:
            return 1, "contains_any:" + e
    return 0, "contains_any"


def _score_numbers(ax, t, rule, text):
    """numeric (final number) and all_numbers (every expected number appears)."""
    if t == "numeric":
        x, _tok, is_pct = ax.extract_final_number(text)
        if x is None:
            return 0, "no_number"
        ok, _v, how = ax.numbers_match(x, rule["expected"], is_pct)
        if not ok and rule.get("bare_percent") and not is_pct:
            ok, _v, how = ax.numbers_match(x, rule["expected"], True)
            how = "bare_percent" if ok else how
        return int(ok), how
    found = [f for f in (ax.parse_number(m.group(0)) for m in NUM_RE.finditer(text)) if f is not None]
    ok = all(any(ax.numbers_match(f, e)[0] for f in found) for e in rule["expected"])
    return int(ok), "all_numbers"


def score_lenient(ax, rule, text, bench=None):
    """(pass 1, 0 or None, rule used) of one answer, without the option list rule."""
    t = rule["type"]
    if t == "unknown":
        return None, "unknown:" + rule.get("why", "")
    if text is None or not text.strip():
        return 0, "empty_response"
    if "dataset" in rule:
        if t == "unit_tests":
            return score_unit_tests(text, bench.row(rule["dataset"], rule["sample_id"]))
        rule = dict(rule, expected=bench.expected(rule["dataset"], rule["sample_id"]))
        if t == "mcq_letter":
            return score_mcq(text, rule["expected"])
    if t == "prompt_reqs":
        return score_prompt_reqs(text, rule)
    if t in ("contains", "contains_all", "contains_any"):
        return _score_contains(ax, t, rule, text)
    if t in ("numeric", "all_numbers"):
        return _score_numbers(ax, t, rule, text)
    raise ValueError("unknown rule type %s" % t)


def score(ax, rule, text, bench=None):
    """(pass, rule used) with the option list rule: listing options without choosing is wrong."""
    p, how = score_lenient(ax, rule, text, bench)
    if p == 1 and rule.get("no_option_lists") and is_option_list(text):
        return 0, "option_list"
    return p, how


def apply_rows(con, rows, criterion, assessed_by, reassess, on_quality=None):
    """Write the scored pass of each planned row to its winning attempt and assess the goal; one commit."""
    from core.attribution.success_assessment import assess_success
    for r in rows:
        if r.get("no_verdict"):                 # 46.27: no verdict stored
            continue
        if r["write_pass"] and r["attempt_id"] is not None:
            con.execute("UPDATE goal_attempt SET pass_fail = ?, normalized_score = ? WHERE attempt_id = ?",
                        (r["new_pass"], float(r["new_pass"]), r["attempt_id"]))
        assess_success(con, r["goal_id"], criterion, assessed_by, reassess)
        o = r.get("_outcome")
        if o and r["attempt_id"] is not None:
            # 46.18b: four separate outcome fields, version and evidence
            con.execute("UPDATE goal_attempt SET completed = ?, verified_correct = ?, infra_failure = ?, "
                        "verifier_failure = ?, verifier_version = ?, verifier_evidence = ? WHERE attempt_id = ?",
                        (o["completed"], o["verified_correct"], o["infra_failure"], o["verifier_failure"],
                         o["verifier_version"], o["verifier_evidence"], r["attempt_id"]))
            # the judgment row goes through the output_quality extension, like live and back scoring
            from core.attribution.verifiers import persist_quality
            qid = persist_quality(con, r)
            if on_quality and qid:              # 46.24: added row recorded for undo
                on_quality(qid, r["attempt_id"])
    con.commit()
