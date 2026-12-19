"""tests/test_46_18c2.py: benchmark fixtures (activation, refusal, reset), snapshot builder, stub null contract."""
import os
import sqlite3
import sys
import tempfile
import unittest

from core.execution.tools import fixtures as fx

HERE = os.path.dirname(os.path.abspath(__file__))


def _setup(tmp, tamper=None):
    snap = os.path.join(tmp, "snap.db")
    sqlite3.connect(snap).execute("CREATE TABLE runs (run_id INTEGER)")
    fdir = os.path.join(tmp, "files")
    os.makedirs(fdir)
    open(os.path.join(fdir, "in.txt"), "w").write("frozen")
    shas = {"in.txt": fx.sha256_file(os.path.join(fdir, "in.txt"))}
    ssha = fx.sha256_file(snap)
    fv = fx.fixture_version(ssha, shas, "c1")
    cfg = os.path.join(tmp, "b.yaml")
    open(cfg, "w").write("fixture_version: %s\nstub_contract: c1\nsnapshot:\n  path: %s\n  sha256: %s\n"
                         "files:\n  dir: %s\n  sha256:\n    in.txt: %s\nstub_delays_s:\n  \"/metrics\": 0.01\n"
                         % (fv, snap, ssha, fdir, shas["in.txt"]))
    if tamper:
        open(os.path.join(fdir, "in.txt"), "w").write("changed")
    return cfg, fv


class TestFixtures(unittest.TestCase):
    def setUp(self):
        fx._STATE.clear()
        self.env = dict(os.environ)

    def tearDown(self):
        fx._STATE.clear()
        os.environ.clear()
        os.environ.update(self.env)

    def test_activate_and_reset(self):
        cfg, fv = _setup(tempfile.mkdtemp())
        st = fx.activate(cfg)
        self.assertEqual((os.environ["ALEMS_FIXTURE_VERSION"], st["fixture_version"]), (fv, fv))
        wd = st["workdir"]
        open(os.path.join(wd, "written.txt"), "w").write("x")
        fx.reset_workdir()
        self.assertEqual(sorted(os.listdir(wd)), ["in.txt"])

    def test_changed_file_refused(self):
        cfg, _ = _setup(tempfile.mkdtemp(), tamper=True)
        with self.assertRaises(fx.BenchmarkFixtureError):
            fx.activate(cfg)

    def test_version_covers_everything(self):
        a = fx.fixture_version("s", {"a": "1"}, "c")
        self.assertNotEqual(a, fx.fixture_version("s", {"a": "2"}, "c"))
        self.assertNotEqual(a, fx.fixture_version("s", {"a": "1"}, "d"))
        self.assertNotEqual(a, fx.fixture_version("t", {"a": "1"}, "c"))

    def test_off_by_default(self):
        os.environ.pop("ALEMS_BENCHMARK", None)
        self.assertFalse(fx.benchmark_mode())
        self.assertEqual(fx.endpoint_delay_s("/metrics"), 0.0)


class TestSnapshotBuilder(unittest.TestCase):
    def test_copies_tables_and_views(self):
        sys.path.insert(0, os.path.join(HERE, "..", "scripts", "benchmark"))
        import build_snapshot_v2 as b
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "src.db")
        c = sqlite3.connect(src)
        c.executescript("CREATE TABLE t1 (a INTEGER, b TEXT); INSERT INTO t1 VALUES (1, 'x'), (2, NULL);"
                        "CREATE VIEW v1 AS SELECT a FROM t1;")
        c.commit()
        b.TABLES, b.VIEWS = ["t1"], ["v1"]
        dst = os.path.join(tmp, "snap.db")
        self.assertEqual(b.build(src, dst), {"t1": 2})
        self.assertEqual(sqlite3.connect(dst).execute("SELECT COUNT(*) FROM v1").fetchone()[0], 2)
        with self.assertRaises(SystemExit):
            b.build(src, dst)                     # never overwritten


if __name__ == "__main__":
    unittest.main()
