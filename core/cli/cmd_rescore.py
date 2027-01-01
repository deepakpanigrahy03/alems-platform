"""
core/cli/cmd_rescore.py: `alems rescore` - score stored answers and assess goal success.

Author: Deepak Panigrahy
Date: 2026-12-04
Version: 1.0.0

    alems rescore [--store DB] [--criterion pass_fail] [--rules FILE] [--benchmark-cache DIR]
                  [--audit CSV] [--reassess] [--apply --backup FILE]

Dry run by default: the store is opened read only, every goal is scored, the counts of
success under the criterion are printed before and after, and an audit CSV (goal, task,
rule used, pass, answer excerpt) is written when asked. --apply first copies the whole
store to --backup (refused if that file exists), then writes the winning attempt's
pass_fail and normalized_score (a value already there is kept unless --reassess) and
assesses each goal (core/attribution/success_assessment.py). CPU only.
"""

import argparse
import csv
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RULES = ENGINE_ROOT / "config" / "rescore_rules.json"
SQL_GOALS = ("SELECT e.goal_id, e.task_id, e.workflow_type, e.winning_run_id, e.success_assessed, "
             "e.success_criterion, a.attempt_id, a.pass_fail, "
             "(SELECT COUNT(DISTINCT g2.goal_id) FROM v_goal_attempt g2 WHERE g2.run_id = e.winning_run_id) shared, "
             "(SELECT COUNT(*) FROM goal_attempt x JOIN runs rr ON rr.run_id = x.run_id WHERE x.goal_id = e.goal_id) n_runs "
             "FROM goal_execution e LEFT JOIN v_goal_attempt a ON a.goal_id = e.goal_id AND a.is_winning = 1 "
             "ORDER BY e.goal_id")


def _args(argv):
    p = argparse.ArgumentParser(prog="alems rescore", description=__doc__.split("\n")[3])
    p.add_argument("--store", help="store path (default: the resolved store, as for alems run)")
    p.add_argument("--criterion", default=None, help="success criterion (default: the platform default)")
    p.add_argument("--rules", default=str(DEFAULT_RULES), help="rule file (default config/rescore_rules.json)")
    p.add_argument("--benchmark-cache", help="cached datasets for gsm8k_d_, mmlu_d_, humaneval_d_ goals")
    p.add_argument("--audit", help="write the per goal audit CSV here")
    p.add_argument("--reassess", action="store_true", help="replace values already assessed or scored")
    p.add_argument("--apply", action="store_true", help="write to the store (default: dry run)")
    p.add_argument("--backup", help="row backup file (default: rescore_backup_<time>.db next to the store)")
    p.add_argument("--backup-full", help="also copy the whole store first (slow on a big store; never while runs write)")
    p.add_argument("--undo", help="row backup file of an earlier --apply: put those rows back (dry run unless --apply)")
    p.add_argument("--goal-from", type=int, help="first goal_id to rescore (default: all)")
    p.add_argument("--goal-to", type=int, help="last goal_id to rescore, included (default: all)")
    p.add_argument("--judge", choices=["primary", "second"], help="judge model verdicts for goals without a rule")
    p.add_argument("--judge-config", help="judge config (default config/rescore_judge.yaml)")
    p.add_argument("--sample", type=float, default=0.10, help="second judge: fraction per task category")
    p.add_argument("--seed", type=int, default=1212, help="second judge: sample seed")
    p.add_argument("--limit", type=int, help="judge only the first N goals (pilot)")
    p.add_argument("--kappa", action="store_true", help="agreement of primary and second judge")
    p.add_argument("--handcheck", type=int, help="write N random verdicts for a human agreement check")
    p.add_argument("--handcheck-out", default="/tmp/judge_handcheck.csv", help="hand check CSV path")
    return p.parse_args(argv)


def _store(path):
    if path:
        return path
    from core.storage.resolver import resolve_store
    return str(resolve_store())


# 46.27: goals that cannot be judged get no verdict, never success 0 (Deepak, 2026-12-27)
NO_VERDICT = ("no_run", "no_question", "candidate_crash")
SQL_QUESTION = ("SELECT li.prompt FROM llm_interactions li WHERE li.run_id = ? AND li.prompt IS NOT NULL "
                "ORDER BY li.interaction_id LIMIT 1")          # 46.34: the question a code answer may quote
SQL_NO_QUESTION = ("SELECT 1 FROM goal_attempt x JOIN llm_interactions li ON li.run_id = x.run_id "
                   "WHERE x.goal_id = ? AND li.prompt LIKE '%Task: None%' LIMIT 1")


def _score_goal(con, g, rules, ax, bench):
    """(pass 1, 0 or None, how, answer text) of one goal from its winning run."""
    if not g.get("n_runs"):                        # 46.27: nothing was measured
        return None, "no_run", None
    if con.execute(SQL_NO_QUESTION, (g["goal_id"],)).fetchone():   # 46.27: question never sent
        return None, "no_question", None
    from core.attribution import rescore as rs
    # 46.18b: verifier rule types produce the four outcome fields, kept on the goal for apply
    _rule = rs.rule_for(g["task_id"] or "", rules)
    if _rule is not None and _rule["type"] in ("bfcl_state", "code_exec", "code_or_formula",
                                               "fixture_check", "grounded_check"):  # 46.18c3
        g["_outcome"] = _verify(con, g, _rule)
        g["_rule"] = _rule
        return g["_outcome"]["verified_correct"], g["_outcome"]["how"], None
    if g["winning_run_id"] is None:
        return None, "not_completed", None     # success 0 by the criterion; nothing to score
    if g["shared"] and g["shared"] > 1:
        return None, "shared_run_ambiguous", None
    rule = rs.rule_for(g["task_id"] or "", rules)
    if rule is None:
        return None, "no_rule", None
    if "dataset" in rule and bench is None:
        return None, "no_benchmark_cache", None
    if rule["type"] == "tools_ok":
        p, how = rs.score_tools(con, g["winning_run_id"], rule)
        return p, how, None
    r = con.execute(rs.SQL_LAST, (g["winning_run_id"],)).fetchone()
    text = r[0] if r else None
    p, how = rs.score(ax, rule, text, bench)
    return p, how, text


def _manual_goals(con):
    """Goals with a reviewed (manual) verdict, which rescore never touches (46.29)."""
    cols = [r[1] for r in con.execute("PRAGMA table_info(goal_execution)")]
    if "success_assessed_by" not in cols:
        return set()
    return {r[0] for r in con.execute(
        "SELECT goal_id FROM goal_execution WHERE success_assessed_by LIKE 'manual:%'")}


def _plan(con, rules, ax, bench, criterion, reassess, goal_from=None, goal_to=None):
    """Per goal: the scored pass and the success value before and after (nothing written)."""
    manual = _manual_goals(con)                  # 46.29: reviewed verdicts are never rescored
    from core.attribution.success_assessment import criterion_value
    rows = []
    for g in (dict(zip([d[0] for d in cur.description], r)) for cur in [con.execute(SQL_GOALS)] for r in cur):
        if (goal_from is not None and g["goal_id"] < goal_from) or \
                (goal_to is not None and g["goal_id"] > goal_to):   # 46.26 goal range
            continue
        if g["goal_id"] in manual:                   # 46.29
            continue
        p, how, text = _score_goal(con, g, rules, ax, bench)
        keep = g["pass_fail"] is not None and not reassess
        pf = g["pass_fail"] if keep or p is None else p
        after = criterion_value(criterion, g["winning_run_id"] is not None, pf, None if pf is None else float(pf))
        if (how or "").split(":")[0] in NO_VERDICT:  # 46.27: no verdict, nothing written
            p, after = None, None
            g["_outcome"], g["no_verdict"] = None, True
        before = g["success_assessed"] if g["success_criterion"] == criterion else None
        rows.append(dict(g, new_pass=p, how=how, text=text, write_pass=(p is not None and not keep),
                         before=before, after=after if (before is None or reassess) else before))
    return rows


def _report(rows, criterion, scorer_ver):
    print("criterion %s · scorer %s · %d goals" % (criterion, scorer_ver, len(rows)))
    for label, key in (("before", "before"), ("after", "after")):
        c = Counter("NULL" if r[key] is None else str(r[key]) for r in rows)
        print("  %-6s success 1: %5d   0: %5d   NULL: %5d" % (label, c["1"], c["0"], c["NULL"]))
    print("  rules used:", dict(Counter(r["how"].split(":")[0] for r in rows).most_common()))
    print("  pass_fail to write: %d" % sum(1 for r in rows if r["write_pass"]))


def _write_audit(path, rows):
    keys = ["goal_id", "task_id", "workflow_type", "winning_run_id", "how", "new_pass", "before", "after"]
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(keys + ["answer_excerpt"])
        for r in rows:
            w.writerow([r[k] for k in keys] + [(r["text"] or "")[:300].replace("\n", " ")])
    print("audit %s" % path)


def handle_rescore(argv):
    """CLI entry; returns a process exit code."""
    from core.attribution import rescore as rs
    from core.attribution.success_assessment import DEFAULT_CRITERION
    a = _args(argv)
    if a.undo:                             # 46.24 row backup undo
        from core.attribution import rescore_backup as rb
        return rb.undo(_store(a.store), a.undo, apply=a.apply)
    if a.kappa or a.judge:                 # judge path: core/attribution/rescore_judge.py (writer module)
        from core.attribution import rescore_judge as rj
        return rj.handle(a, _store(a.store))
    store, criterion = _store(a.store), a.criterion or DEFAULT_CRITERION
    rules = json.load(open(a.rules))
    ax, ver = rs.load_scorer(str(ENGINE_ROOT))
    bench = rs.Benchmarks(a.benchmark_cache) if a.benchmark_cache else None
    con = sqlite3.connect("file:%s?mode=ro" % store, uri=True)
    prov = rs.provenance(str(ENGINE_ROOT), a.rules)                           # 46.34
    print("provenance %s" % prov)
    rows = _plan(con, rules, ax, bench, criterion, a.reassess, a.goal_from, a.goal_to)
    for _r in rows:
        if _r.get("_outcome"):
            _r["_outcome"]["verifier_version"] = "%s|%s" % (_r["_outcome"].get("verifier_version"), prov)
    if a.goal_from is not None or a.goal_to is not None:
        print("goal range %s to %s: %d goals" % (a.goal_from, a.goal_to, len(rows)))
    print("store %s" % store)
    _report(rows, criterion, ver)
    if a.audit:
        _write_audit(a.audit, rows)
    if not a.apply:
        print("dry run: nothing written. Add --apply (a row backup is made first)."); return 0
    from core.attribution import rescore_backup as rb          # 46.24
    bpath = a.backup or rb.default_path(store)
    for f in (bpath, a.backup_full):
        if f and os.path.exists(f):
            print("STOP  backup file exists: %s" % f); return 2
    con.close()
    con = sqlite3.connect(store, timeout=60)                    # waits for a live writer
    if a.backup_full:
        with sqlite3.connect(a.backup_full) as dst:
            con.backup(dst)                                     # optional whole store copy
        print("full backup %s" % a.backup_full)
    by = "rescore:%s:%s:%s" % (rs.RESCORE_VERSION, ver, prov)   # 46.34: rules and code named
    na, ng = rb.snapshot(con, rows, bpath, store, a.rules, by)
    print("row backup %s (%d attempts, %d goals)" % (bpath, na, ng))
    rec = rb.Recorder(bpath)
    try:
        rs.apply_rows(con, rows, criterion, by, a.reassess, on_quality=rec.add)
    except BaseException:
        rec.close("partial")
        print("STOP  apply stopped partway; undo with: alems rescore --undo %s --apply" % bpath)
        raise
    rec.close()
    nv = sum(1 for r in rows if r.get("no_verdict"))                     # 46.33: say what was written
    nw = sum(1 for r in rows if r.get("write_pass") and not r.get("no_verdict"))
    print("applied: %d goals in range: %d assessed, %d without a verdict (nothing written); "
          "%d pass values written, %d quality rows added" % (len(rows), len(rows) - nv, nv, nw, rec.n))
    print("undo with: alems rescore --undo %s --apply" % bpath)
    return 0


if __name__ == "__main__":
    sys.exit(handle_rescore(sys.argv[1:]))

def _verify(con, g, rule):
    """Outcome of one goal's winning (or last) attempt by a 46.18b verifier."""
    from core.attribution import rescore as rs, verifiers as vf
    if rule["type"] in ("fixture_check", "grounded_check"):   # 46.18c3
        from core.attribution import fixture_verifiers as _fxv
        return _fxv.verify(con, g, rule)
    completed = 1 if g.get("winning_run_id") is not None else 0
    if rule["type"] == "bfcl_state":
        r = con.execute("SELECT span_id FROM v_goal_attempt WHERE attempt_id = ?", (g.get("attempt_id"),)).fetchone()
        return vf.verify_bfcl(con, {"span_id": r[0] if r else None, "completed": completed}, g["task_id"])
    r = con.execute(rs.SQL_LAST, (g["winning_run_id"],)).fetchone() if completed else None
    q = con.execute(SQL_QUESTION, (g["winning_run_id"],)).fetchone() if completed else None   # 46.34
    return vf.verify_code(r[0] if r else None, rule, completed, question=q[0] if q else None)
