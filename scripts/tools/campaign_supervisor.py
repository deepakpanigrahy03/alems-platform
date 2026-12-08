#!/usr/bin/env python3
"""Campaign supervisor: runs a list of A-LEMS sequence plans one after another and
recovers from the failures we have seen, without a person watching.

Works on Linux (GB10, x86) and macOS (M4). Standard library only.

For each plan, in order:
  - runs   <python> <start_or_resume> --max-resumes N <plan>   from the sandbox folder
    (start_or_resume starts the plan, or resumes its open session; a killed session
    reruns as a new attempt and is never counted twice)
  - exit 0                       -> plan done, go to the next plan
  - killed by a signal (-9, -15, 137, 143) or stalled (log silent for --stall-min)
                                 -> record the event and free memory, wait until free
                                    memory is back above --min-free-pct (at most 15 min),
                                    then resume the same plan (at most --max-retries)
  - exit 3 (resume limit reached) or any other exit code
                                 -> stop the chain and record why (never restarts a plan
                                    that may already have finished)
Every minute it writes a heartbeat (status JSON) and records free memory; every event
goes to an append-only JSONL log. `--status` prints the heartbeat.

Usage:
  campaign_supervisor.py --machine NAME --sandbox SANDBOX_DIR --detach PLAN1.yaml PLAN2.yaml
  campaign_supervisor.py --machine NAME --sandbox SANDBOX_DIR --status
Files go to <sandbox>/artifacts/supervisor/ unless --log-dir is given.
"""
import argparse
import json
import os
import platform
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

KILL_CODES = {-9, -15, 137, 143}
RESUME_LIMIT_CODE = 3


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def free_memory_pct():
    """Free memory as a percentage, or None if it cannot be read."""
    try:
        if platform.system() == "Darwin":
            out = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=20).stdout
            m = re.search(r"free percentage:\s*(\d+)%", out)
            return float(m.group(1)) if m else None
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = float(v.split()[0])
        return round(100.0 * info["MemAvailable"] / info["MemTotal"], 1)
    except Exception:
        return None


class Supervisor:
    def __init__(self, a, log_dir):
        self.a = a
        self.log_dir = log_dir
        log_dir.mkdir(parents=True, exist_ok=True)
        self.status_path = log_dir / f"supervisor_{a.machine}.status.json"
        self.events_path = log_dir / f"supervisor_{a.machine}.events.jsonl"
        self.state = {"machine": a.machine, "state": "starting", "plan": None, "plan_index": 0,
                      "plans_total": len(a.plans), "retries": 0, "last_event": None,
                      "started": now(), "pid": os.getpid()}

    def event(self, kind, **kw):
        rec = {"time": now(), "machine": self.a.machine, "event": kind, "plan": self.state["plan"],
               "free_mem_pct": free_memory_pct(), **kw}
        with open(self.events_path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        self.state["last_event"] = f"{rec['time']} {kind}"
        print(f"[{rec['time']}] SUPERVISOR {kind} {kw}", flush=True)
        self.heartbeat()

    def heartbeat(self, **kw):
        self.state.update(kw, heartbeat=now(), free_mem_pct=free_memory_pct())
        tmp = self.status_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        tmp.replace(self.status_path)

    def wait_for_memory(self):
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            pct = free_memory_pct()
            if pct is None or pct >= self.a.min_free_pct:
                return pct
            self.heartbeat(state="waiting_for_memory")
            time.sleep(30)
        return free_memory_pct()

    def run_once(self, plan, log_path):
        """Run start_or_resume for one plan. Returns (exit_code, reason)."""
        cmd = [sys.executable, os.path.expanduser(self.a.start_or_resume),
               "--max-resumes", str(self.a.max_resumes), plan]
        with open(log_path, "a") as logf:
            logf.write(f"\n===== {now()} supervisor runs: {' '.join(cmd)}\n")
            logf.flush()
            proc = subprocess.Popen(cmd, cwd=os.path.expanduser(self.a.sandbox), stdout=logf,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    start_new_session=True)
            last_size, last_change, last_beat = -1, time.monotonic(), 0.0
            while True:
                code = proc.poll()
                if code is not None:
                    return code, "exit"
                size = log_path.stat().st_size
                if size != last_size:
                    last_size, last_change = size, time.monotonic()
                elif time.monotonic() - last_change > self.a.stall_min * 60:
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=60)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                    return proc.returncode, "stall"
                if time.monotonic() - last_beat >= 60:
                    self.heartbeat(state="running", child_pid=proc.pid)
                    last_beat = time.monotonic()
                time.sleep(self.a.poll_s)

    def run(self):
        log_path = Path(os.path.expanduser(self.a.log)) if self.a.log else \
            self.log_dir / f"supervised_{self.a.machine}_{time.strftime('%Y%m%d_%H%M')}.log"
        self.event("chain_start", plans=self.a.plans, log=str(log_path))
        for i, plan in enumerate(self.a.plans):
            self.state.update(plan=Path(plan).name, plan_index=i + 1, retries=0)
            self.event("plan_start")
            while True:
                code, reason = self.run_once(plan, log_path)
                if code == 0 and reason == "exit":
                    self.event("plan_done")
                    break
                if reason == "stall" or code in KILL_CODES:
                    kind = "stall" if reason == "stall" else "killed"
                    self.state["retries"] += 1
                    self.event(kind, exit_code=code, retry=self.state["retries"])
                    if self.state["retries"] > self.a.max_retries:
                        self.event("chain_stopped", why="retry limit reached")
                        self.heartbeat(state="stopped")
                        return 2
                    pct = self.wait_for_memory()
                    self.event("resuming", free_mem_pct_now=pct)
                    continue
                why = "resume limit reached (start_or_resume exit 3)" if code == RESUME_LIMIT_CODE \
                    else f"unexpected exit code {code}; not restarting a plan that may have finished"
                self.event("chain_stopped", exit_code=code, why=why)
                self.heartbeat(state="stopped")
                return 1
        self.event("chain_done")
        self.heartbeat(state="done")
        return 0


def detach():
    """Leave the terminal: closing it never stops the chain (Linux and macOS)."""
    if os.fork() > 0:
        os._exit(0)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--sandbox")
    ap.add_argument("--start-or-resume")
    ap.add_argument("--max-resumes", type=int, default=5)
    ap.add_argument("--max-retries", type=int, default=5)
    ap.add_argument("--stall-min", type=float, default=30.0)
    ap.add_argument("--min-free-pct", type=float, default=30.0)
    ap.add_argument("--poll-s", type=float, default=5.0)
    ap.add_argument("--log")
    ap.add_argument("--log-dir", help="default: <sandbox>/artifacts/supervisor")
    ap.add_argument("--detach", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("plans", nargs="*")
    a = ap.parse_args()

    if a.log_dir:
        log_dir = Path(os.path.expanduser(a.log_dir))
    elif a.sandbox:
        log_dir = Path(os.path.expanduser(a.sandbox)) / "artifacts" / "supervisor"
    else:
        ap.error("--sandbox or --log-dir is required")
    if a.status:
        p = log_dir / f"supervisor_{a.machine}.status.json"
        print(p.read_text() if p.exists() else f"no status file at {p}")
        ev = log_dir / f"supervisor_{a.machine}.events.jsonl"
        if ev.exists():
            print("last events:")
            for line in ev.read_text().splitlines()[-5:]:
                print(" ", line)
        return 0
    if not a.start_or_resume:
        engine = Path(__file__).resolve().parent / "sequence_start_or_resume.py"
        a.start_or_resume = str(engine)
    if not (a.sandbox and a.plans):
        ap.error("--sandbox and at least one plan are required")
    if not Path(os.path.expanduser(a.start_or_resume)).is_file():
        ap.error(f"start_or_resume not found: {a.start_or_resume}")
    for p in a.plans:
        if not Path(os.path.expanduser(p)).is_file():
            ap.error(f"plan not found: {p}")
    a.plans = [os.path.expanduser(p) for p in a.plans]
    if a.detach:
        print(f"supervisor detaching; status: {sys.argv[0]} --machine {a.machine} --sandbox {a.sandbox} --status", flush=True)
        detach()
    return Supervisor(a, log_dir).run()


if __name__ == "__main__":
    sys.exit(main())
