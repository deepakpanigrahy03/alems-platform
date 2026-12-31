"""46.32b repair tool. Author: Deepak Panigrahy. Run: python3 tests/test_repair_goal_records.py"""
import importlib.util, os, sqlite3, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("rg", os.path.join(HERE, "scripts", "tools", "repair_goal_records.py"))
rg = importlib.util.module_from_spec(spec); spec.loader.exec_module(rg)


def main():
    d = tempfile.mkdtemp(); s = os.path.join(d, "s.db"); b = os.path.join(d, "b.db")
    con = sqlite3.connect(s)
    con.executescript("""
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, success_assessed INTEGER, success_criterion TEXT,
      success_assessed_by TEXT);
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, status TEXT, outcome TEXT NOT NULL,
      abort_reason TEXT, run_id INTEGER, finished_at TEXT, finished_at_ns INTEGER, pass_fail INTEGER,
      normalized_score REAL, verified_correct INTEGER);
    INSERT INTO goal_execution VALUES (3445, NULL, NULL, NULL), (3942, 1, 'pass_fail', 'rescore:v1:x'),
      (3946, 0, 'pass_fail', 'rescore:v1:x');
    INSERT INTO goal_attempt VALUES (1, 3445, 'running', 'failure', NULL, -1, NULL, NULL, NULL, NULL, NULL),
      (2, 3942, 'success', 'success', NULL, 10, 'x', 1, 1, 1.0, 1), (3, 3946, 'success', 'success', NULL, 11, 'x', 1, 0, 0.0, 0);
    """); con.commit()
    before = [con.execute("SELECT * FROM %s ORDER BY 1" % t).fetchall() for t in ("goal_execution", "goal_attempt")]
    con.close()
    assert rg.main(["--store", s]) == 0
    assert rg.main(["--store", s, "--apply", "--backup", b]) == 0
    con = sqlite3.connect(s)
    assert con.execute("SELECT status, abort_reason, finished_at, finished_at_ns, outcome FROM goal_attempt WHERE attempt_id = 1"
                       ).fetchone() == ("cancelled", "heat_stop", "2026-12-23 18:57:04+00:00", 1798052224000000000, "failure")
    assert con.execute("SELECT success_assessed, success_assessed_by FROM goal_execution WHERE goal_id = 3942"
                       ).fetchone() == (None, "manual:pilot1_excluded")
    assert con.execute("SELECT pass_fail, verified_correct FROM goal_attempt WHERE attempt_id = 3").fetchone() == (None, None)
    con.close()
    assert rg.main(["--store", s]) == 2                     # 3445 no longer running: stops
    assert rg.main(["--store", s, "--undo", b, "--apply"]) == 0
    con = sqlite3.connect(s)
    assert [con.execute("SELECT * FROM %s ORDER BY 1" % t).fetchall() for t in ("goal_execution", "goal_attempt")] == before
    con.close()
    assert rg.main(["--store", "/home/dpani/paper3_frozen_20261230/store/experiments.db"]) == 2
    print("test_repair_goal_records: ok")


if __name__ == "__main__":
    main()
