#!/usr/bin/env python3
"""
scripts/benchmark/build_snapshot_v2.py: frozen store snapshot for benchmark mode (SPEC 46.18c2).

Copies, read only from the source store, every table the database_query tool allows plus the tables the
three allowed views read, with their original CREATE statements and explicit column lists (MSC-6), then
the three views. Full columns are kept for these tables: the model may query any column, and a trimmed
table would make valid queries fail. Refuses to overwrite an existing snapshot.
Usage: build_snapshot_v2.py <source store> <snapshot path>
"""
import os
import sqlite3
import sys

TABLES = ["runs", "experiments", "goal_execution", "goal_attempt", "energy_attribution", "orchestration_events",
          "normalization_factors", "task_categories",
          "hallucination_events", "tool_failure_events", "output_quality"]   # last three: read by the views
VIEWS = ["v_goal_energy_decomposition", "v_failure_energy_taxonomy", "v_quality_energy_frontier"]


def build(src: str, dst: str) -> dict:
    if os.path.exists(dst):
        raise SystemExit("snapshot exists, not overwritten: %s" % dst)
    s = sqlite3.connect("file:%s?mode=ro" % src, uri=True)
    d = sqlite3.connect(dst)
    counts = {}
    for t in TABLES:
        sql = s.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
        if not sql:
            raise SystemExit("table missing in source: %s" % t)
        d.execute(sql[0])
        cols = [r[1] for r in s.execute("PRAGMA table_info(%s)" % t)]
        rows = s.execute("SELECT %s FROM %s" % (", ".join(cols), t)).fetchall()
        d.executemany("INSERT INTO %s (%s) VALUES (%s)" % (t, ", ".join(cols), ", ".join("?" * len(cols))), rows)
        counts[t] = len(rows)
    for v in VIEWS:
        sql = s.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name=?", (v,)).fetchone()
        if not sql:
            raise SystemExit("view missing in source: %s" % v)
        d.execute(sql[0])
    d.commit()
    for v in VIEWS:
        d.execute("SELECT * FROM %s LIMIT 1" % v).fetchall()   # every view must run on the snapshot
    d.execute("VACUUM")
    d.close()
    os.chmod(dst, 0o444)                                       # frozen: read only on disk too
    return counts


if __name__ == "__main__":
    c = build(sys.argv[1], sys.argv[2])
    for t, n in c.items():
        print("%-24s %d" % (t, n))
