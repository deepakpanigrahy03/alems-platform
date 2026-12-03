#!/usr/bin/env python3
"""
scripts/tools/sequence_start_or_resume.py: start a sequencer plan, or resume its running session.

Meant to be the command an external thermal supervisor runs (and reruns after a stop):
  * no session of this plan is running in the store  -> alems sequence <plan>
  * a session of this plan is still 'running'        -> alems sequence --resume <session_id>
    (a supervisor stop kills the process, so the session row stays 'running')
The session id comes from the store (energy_validation_seq_sessions), never from a log.

On resume, the stop facts (time, sensor and temperature of the last supervisor alarm, the step and
attempt that were running, the resume number) are passed to the sequencer in ALEMS_RESUME_REASON;
the sequencer writes them as reason_code 'thermal_stop' on the attempt it closes, through its own
writer (no second writer on the store). Past --max-resumes for one session, it stops for good
(exit 3) with one clear line, so a hot night never loops.

  python3 scripts/tools/sequence_start_or_resume.py [--max-resumes 5] [--supervisor-log LOG] [--store DB] PLAN
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

ALARM = re.compile(r"^(\S+ \S+) ALARM hottest ([\d.]+) C \((\S+)\)")


def log(msg):
    print("[%s] start-or-resume: %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def store_path():
    """The store of the folder we run in, from `alems dev status` (as the supervisor wrapper does)."""
    out = subprocess.run(["alems", "dev", "status"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.strip().startswith("Store:"):
            return line.split(":", 1)[1].strip()
    raise SystemExit("start-or-resume: no store from 'alems dev status'")


def last_alarm(path):
    """(time, temperature, sensor) of the last ALARM line in the supervisor log, or Nones."""
    if not path or not os.path.exists(path):
        return None, None, None
    hit = None
    with open(path, errors="replace") as fh:
        for line in fh:
            m = ALARM.match(line)
            if m:
                hit = m
    return (hit.group(1), float(hit.group(2)), hit.group(3)) if hit else (None, None, None)


def decide(con, plan_abs, plan_given):
    """(session_id or None, resumes so far, running attempt (id, step condition) or None)."""
    row = con.execute("SELECT session_id FROM energy_validation_seq_sessions WHERE plan_path IN (?, ?) "
                      "AND status = 'running' ORDER BY session_id DESC LIMIT 1", (plan_abs, plan_given)).fetchone()
    if row is None:
        return None, 0, None
    sid = row[0]
    resumes = con.execute("SELECT COUNT(*) FROM energy_validation_seq_attempts a JOIN energy_validation_seq_steps s "
                          "USING(step_id) WHERE s.session_id = ? AND a.reason_code = 'thermal_stop'", (sid,)).fetchone()[0]
    att = con.execute("SELECT a.attempt_id, s.condition FROM energy_validation_seq_attempts a JOIN "
                      "energy_validation_seq_steps s USING(step_id) WHERE s.session_id = ? AND "
                      "a.execution_status = 'running' ORDER BY a.attempt_id DESC LIMIT 1", (sid,)).fetchone()
    return sid, resumes, att


def main(argv=None, execvp=os.execvp):
    p = argparse.ArgumentParser(description="start a sequencer plan or resume its running session")
    p.add_argument("plan")
    p.add_argument("--max-resumes", type=int, default=5)
    p.add_argument("--supervisor-log", default=os.environ.get("THERMAL_SUPERVISOR_LOG"))
    p.add_argument("--store", default=None)
    a = p.parse_args(argv)
    plan_abs = os.path.realpath(a.plan)
    db = a.store or store_path()
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=30)
    sid, resumes, att = decide(con, plan_abs, a.plan)
    con.close()
    if sid is None:
        log("no running session of %s: starting the plan" % plan_abs)
        execvp("alems", ["alems", "sequence", plan_abs])
        return 0
    if resumes >= a.max_resumes:
        log("RESUME LIMIT REACHED: session %d already resumed %d times after thermal stops; stopping for good. "
            "Check airflow and room temperature, then resume by hand: alems sequence --resume %d"
            % (sid, resumes, sid))
        return 3
    t, temp, sensor = last_alarm(a.supervisor_log)
    detail = {"stop_time": t, "sensor": sensor, "temperature_c": temp, "session_id": sid,
              "attempt_id": att[0] if att else None, "step_condition": att[1] if att else None,
              "resume_no": resumes + 1, "max_resumes": a.max_resumes}
    os.environ["ALEMS_RESUME_REASON"] = json.dumps({"reason_code": "thermal_stop",
                                                    "reason_detail": json.dumps(detail, sort_keys=True)})
    log("resuming session %d (resume %d of %d; stop %s at %s C on %s; interrupted step %s)"
        % (sid, resumes + 1, a.max_resumes, t, temp, sensor, detail["step_condition"]))
    execvp("alems", ["alems", "sequence", "--resume", str(sid)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
