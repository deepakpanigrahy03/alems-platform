"""46.24: rescore row backup round trip. Author: Deepak Panigrahy. Run: python tests/test_rescore_backup.py"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.attribution import rescore_backup as rb  # noqa: E402


def _store(path):
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, pass_fail INTEGER,
      normalized_score REAL, completed INTEGER, verified_correct INTEGER, infra_failure INTEGER,
      verifier_failure INTEGER, verifier_version TEXT, verifier_evidence TEXT);
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, success_assessed INTEGER,
      success_criterion TEXT, success_assessed_by TEXT);
    CREATE TABLE output_quality (quality_id INTEGER PRIMARY KEY, attempt_id INTEGER, goal_id INTEGER);
    CREATE TABLE output_quality_judges (judge_row INTEGER PRIMARY KEY, quality_id INTEGER, attempt_id INTEGER);
    """)
    for i in range(1, 6):
        c.execute("INSERT INTO goal_attempt VALUES (?,?,NULL,NULL,1,NULL,0,NULL,NULL,NULL)", (i, i))
        c.execute("INSERT INTO goal_execution VALUES (?,NULL,NULL,NULL)", (i,))
    c.execute("INSERT INTO output_quality VALUES (1, 1, 1)")
    c.commit()
    return c


def _dump(c):
    return [c.execute("SELECT * FROM goal_attempt ORDER BY attempt_id").fetchall(),
            c.execute("SELECT * FROM goal_execution ORDER BY goal_id").fetchall()]


def main():
    d = tempfile.mkdtemp()
    sp, bp = os.path.join(d, "s.db"), os.path.join(d, "b.db")
    c = _store(sp)
    before = _dump(c)
    rows = [{"attempt_id": i, "goal_id": i} for i in (2, 3, 4)]
    assert rb.snapshot(c, rows, bp, sp, None, "rescore:test") == (3, 3)
    assert not os.path.exists(bp + ".tmp")
    rec = rb.Recorder(bp)
    for i in (2, 3, 4):                                   # what apply_rows writes
        c.execute("UPDATE goal_attempt SET pass_fail=1, normalized_score=1.0, verified_correct=1, "
                  "verifier_version='v', verifier_evidence='e' WHERE attempt_id=?", (i,))
        c.execute("UPDATE goal_execution SET success_assessed=1, success_criterion='c', "
                  "success_assessed_by='rescore:test' WHERE goal_id=?", (i,))
        q = c.execute("INSERT INTO output_quality (attempt_id, goal_id) VALUES (?,?)", (i, i)).lastrowid
        c.execute("INSERT INTO output_quality_judges (quality_id, attempt_id) VALUES (?,?)", (q, i))
        c.commit()
        rec.add(q, i)
    rec.close()
    live = c.execute("INSERT INTO output_quality (attempt_id, goal_id) VALUES (99, 99)").lastrowid
    c.commit()                                            # a live run writing at the same time
    c.close()
    assert rb.undo(sp, bp) == 0                           # dry run changes nothing
    c = sqlite3.connect(sp)
    assert _dump(c) != before
    c.close()
    assert rb.undo(sp, bp, apply=True) == 0
    c = sqlite3.connect(sp)
    assert _dump(c) == before, "rows not restored exactly"
    ids = [r[0] for r in c.execute("SELECT quality_id FROM output_quality ORDER BY quality_id")]
    assert ids == [1, live], ids                          # old row and live row kept
    assert c.execute("SELECT COUNT(*) FROM output_quality_judges").fetchone()[0] == 0
    c.close()
    assert rb.undo(sp, bp, apply=True) == 2               # second undo refused
    assert rb.undo(os.path.join(d, "other.db"), bp) == 2  # wrong store refused
    print("test_rescore_backup: ok")


if __name__ == "__main__":
    main()
