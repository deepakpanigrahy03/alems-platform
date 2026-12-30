"""46.29: verdict corrections. Author: Deepak Panigrahy. Run: python3 tests/test_verdict_corrections.py"""
import importlib.util, json, os, sqlite3, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("vc", os.path.join(HERE, "scripts", "tools", "apply_verdict_corrections.py"))
vc = importlib.util.module_from_spec(spec); spec.loader.exec_module(vc)


def main():
    d = tempfile.mkdtemp(); s, c, b = (os.path.join(d, x) for x in ("s.db", "c.csv", "b.db"))
    con = sqlite3.connect(s)
    con.executescript("""
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, task_id TEXT, success_assessed INTEGER,
      success_criterion TEXT, success_assessed_by TEXT);
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, is_winning INTEGER,
      pass_fail INTEGER, normalized_score REAL, verified_correct INTEGER, verifier_evidence TEXT);
    INSERT INTO goal_execution VALUES (1, 'triviaqa_t1_001', 0, 'pass_fail', 'rescore:v1:x');
    INSERT INTO goal_execution VALUES (2, 'triviaqa_t1_002', 1, 'pass_fail', 'rescore:v1:x');
    INSERT INTO goal_attempt VALUES (11, 1, 1, 0, 0.0, NULL, '{"how": "contains_any"}');
    INSERT INTO goal_attempt VALUES (12, 2, 1, 1, 1.0, NULL, NULL);
    """); con.commit()
    before = [con.execute("SELECT * FROM goal_execution ORDER BY goal_id").fetchall(),
              con.execute("SELECT * FROM goal_attempt ORDER BY attempt_id").fetchall()]
    con.close()
    open(c, "w").write("goal_id,verdict,verdict_before,part,task_id,workflow,reason\n"
                       "1,1,0,block,triviaqa_t1_001,linear,names Ross Bagdasarian\n"
                       "2,0,1,block,triviaqa_t1_002,agentic,another musical\n")
    assert vc.main(["--store", s, "--csv", c]) == 0                        # dry run
    assert vc.main(["--store", s, "--csv", c, "--apply", "--backup", b]) == 0
    con = sqlite3.connect(s)
    assert con.execute("SELECT success_assessed, success_assessed_by FROM goal_execution WHERE goal_id=1").fetchone() == (1, "manual:c.csv")
    pf, ns, vcor, ev = con.execute("SELECT pass_fail, normalized_score, verified_correct, verifier_evidence FROM goal_attempt WHERE attempt_id=11").fetchone()
    assert (pf, ns, vcor) == (1, 1.0, 1) and json.loads(ev)["previous_evidence"] == '{"how": "contains_any"}'
    assert con.execute("SELECT success_assessed FROM goal_execution WHERE goal_id=2").fetchone() == (0,)
    con.close()
    assert vc.main(["--store", s, "--csv", c]) == 2                        # verdict_before no longer matches
    assert vc.main(["--store", s, "--undo", b, "--apply"]) == 0
    con = sqlite3.connect(s)
    assert [con.execute("SELECT * FROM goal_execution ORDER BY goal_id").fetchall(),
            con.execute("SELECT * FROM goal_attempt ORDER BY attempt_id").fetchall()] == before
    con.close()
    print("test_verdict_corrections: ok")


if __name__ == "__main__":
    main()
