"""46.25: goal winner repair round trip. Author: Deepak Panigrahy. Run: python3 tests/test_repair_goal_winner.py"""
import importlib.util
import os
import sqlite3
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("rgw", os.path.join(HERE, "scripts", "tools", "repair_goal_winner.py"))
rgw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rgw)


def main():
    d = tempfile.mkdtemp()
    s, b = os.path.join(d, "s.db"), os.path.join(d, "b.db")
    c = sqlite3.connect(s)
    c.executescript("""
    CREATE TABLE runs (run_id INTEGER PRIMARY KEY);
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, status TEXT, success INTEGER,
      winning_run_id INTEGER, winning_attempt_id INTEGER, updated_at TEXT);
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, run_id INTEGER,
      is_winning INTEGER, outcome TEXT);
    INSERT INTO runs VALUES (10), (20), (30), (40);
    -- 1: the bug (winning attempt with a run, goal without)          -> repaired
    INSERT INTO goal_execution VALUES (1, 'failed', 0, NULL, 101, NULL);
    INSERT INTO goal_attempt VALUES (101, 1, 10, 1, 'success');
    -- 2: real failure                                                 -> kept
    INSERT INTO goal_execution VALUES (2, 'failed', 0, NULL, NULL, NULL);
    INSERT INTO goal_attempt VALUES (102, 2, 20, 0, 'failure');
    -- 3: crashed, no run                                              -> kept
    INSERT INTO goal_execution VALUES (3, 'failed', 0, NULL, NULL, NULL);
    INSERT INTO goal_attempt VALUES (103, 3, -1, 0, 'failure');
    -- 4: already solved                                               -> kept
    INSERT INTO goal_execution VALUES (4, 'solved', 1, 40, 104, NULL);
    INSERT INTO goal_attempt VALUES (104, 4, 40, 1, 'success');
    -- 5: winning attempt whose run is missing                        -> kept
    INSERT INTO goal_execution VALUES (5, 'failed', 0, NULL, 105, NULL);
    INSERT INTO goal_attempt VALUES (105, 5, 99, 1, 'success');
    """)
    c.commit()
    before = c.execute("SELECT goal_id, status, success, winning_run_id, winning_attempt_id FROM goal_execution").fetchall()
    c.close()
    assert rgw.main(["--store", s]) == 0                                  # dry run
    c = sqlite3.connect(s)
    assert c.execute("SELECT goal_id, status, success, winning_run_id, winning_attempt_id FROM goal_execution").fetchall() == before
    assert [r[0] for r in rgw.find(c, 0, 99)] == [1]
    assert rgw.find(c, 2, 99) == []                                       # range respected
    c.close()
    assert rgw.main(["--store", s, "--apply", "--backup", b]) == 0
    c = sqlite3.connect(s)
    assert c.execute("SELECT status, success, winning_run_id, winning_attempt_id FROM goal_execution WHERE goal_id=1").fetchone() == ("solved", 1, 10, 101)
    for g in (2, 3, 4, 5):
        assert c.execute("SELECT goal_id, status, success, winning_run_id, winning_attempt_id FROM goal_execution WHERE goal_id=?", (g,)).fetchone() == before[g - 1]
    c.close()
    assert rgw.main(["--store", s, "--undo", b, "--apply"]) == 0
    c = sqlite3.connect(s)
    assert c.execute("SELECT goal_id, status, success, winning_run_id, winning_attempt_id FROM goal_execution").fetchall() == before
    c.close()
    assert rgw.main(["--store", s, "--undo", b, "--apply"]) == 2          # second undo refused
    print("test_repair_goal_winner: ok")


if __name__ == "__main__":
    main()
