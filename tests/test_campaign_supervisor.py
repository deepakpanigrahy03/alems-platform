"""Tests for campaign_supervisor.py with a fake start_or_resume (no A-LEMS, no hardware)."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUP = ROOT / "scripts" / "tools" / "campaign_supervisor.py"
if not SUP.exists():
    SUP = Path(__file__).resolve().parent / "campaign_supervisor.py"

FAKE = r'''
import os, sys, time, pathlib
plan = sys.argv[-1]
state = pathlib.Path(plan + ".count")
n = int(state.read_text()) if state.exists() else 0
state.write_text(str(n + 1))
behaviour = pathlib.Path(plan).read_text().split()
b = behaviour[min(n, len(behaviour) - 1)]
print("fake run", plan, "attempt", n + 1, "behaviour", b, flush=True)
if b == "ok": sys.exit(0)
if b == "kill": os.kill(os.getpid(), 9)
if b == "stall": time.sleep(600)
if b == "limit": sys.exit(3)
if b == "fail": sys.exit(1)
'''


def run(tmp, plans, extra=()):
    fake = tmp / "fake.py"
    fake.write_text(FAKE)
    env = dict(os.environ)
    cmd = [sys.executable, str(SUP), "--machine", "t", "--sandbox", str(tmp),
           "--start-or-resume", str(fake), "--poll-s", "0.2", "--min-free-pct", "0", *extra, *plans]
    rc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120).returncode
    events = [json.loads(l)["event"] for l in
              (tmp / "artifacts/supervisor/supervisor_t.events.jsonl").read_text().splitlines()]
    return rc, events


def plan(tmp, name, behaviour):
    p = tmp / name
    p.write_text(behaviour)
    return str(p)


def test_two_plans_ok(tmp_path):
    rc, ev = run(tmp_path, [plan(tmp_path, "a", "ok"), plan(tmp_path, "b", "ok")])
    assert rc == 0 and ev.count("plan_done") == 2 and ev[-1] == "chain_done"


def test_killed_then_resumed(tmp_path):
    rc, ev = run(tmp_path, [plan(tmp_path, "a", "kill ok"), plan(tmp_path, "b", "ok")])
    assert rc == 0 and "killed" in ev and "resuming" in ev and ev.count("plan_done") == 2


def test_stall_detected_and_resumed(tmp_path):
    rc, ev = run(tmp_path, [plan(tmp_path, "a", "stall ok")], ["--stall-min", "0.02"])
    assert rc == 0 and "stall" in ev and "plan_done" in ev


def test_resume_limit_stops_chain(tmp_path):
    rc, ev = run(tmp_path, [plan(tmp_path, "a", "limit"), plan(tmp_path, "b", "ok")])
    assert rc == 1 and ev[-1] == "chain_stopped" and "plan_done" not in ev


def test_unexpected_exit_never_restarts(tmp_path):
    p = plan(tmp_path, "a", "fail ok")
    rc, ev = run(tmp_path, [p])
    assert rc == 1 and Path(p + ".count").read_text() == "1"


def test_retry_limit(tmp_path):
    rc, ev = run(tmp_path, [plan(tmp_path, "a", "kill")], ["--max-retries", "2"])
    assert rc == 2 and ev.count("killed") == 3 and ev[-1] == "chain_stopped"


def test_status_prints(tmp_path):
    run(tmp_path, [plan(tmp_path, "a", "ok")])
    out = subprocess.run([sys.executable, str(SUP), "--machine", "t", "--sandbox", str(tmp_path), "--status"],
                         capture_output=True, text=True).stdout
    assert '"state": "done"' in out and "chain_done" in out
