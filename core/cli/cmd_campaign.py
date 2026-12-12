"""
alems campaign run <campaign file> [--run-id ID] [--drop-check NAME] [--detach]
alems campaign status

Runs a whole campaign file unattended under the workload watchdog. Run it from the sandbox
folder (or pass --sandbox). Files go to <sandbox>/artifacts/campaign/:
  <run_id>.jsonl           the campaign journal (authoritative for orchestration)
  <run_id>.status.json     the latest status (read by `alems campaign status`)
  <run_id>/snapshot/       copies and hashes of every input file
  progress_heartbeat.json and recorder_heartbeat.json   read by the stall check
To continue a run after a crash, pass its --run-id: the runner reconciles before any step.
"""
import argparse
import glob
import json
import os
import platform
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

WATCHDOG_DIR_ENV = "ALEMS_WATCHDOG_DIR"


def _parser():
    # type: () -> argparse.ArgumentParser
    p = argparse.ArgumentParser(prog="alems campaign", description="run a campaign file unattended")
    sub = p.add_subparsers(dest="action")
    r = sub.add_parser("run", help="run (or continue) a campaign")
    r.add_argument("campaign_file")
    r.add_argument("--sandbox", default=None, help="sandbox folder (default: current folder)")
    r.add_argument("--run-id", default=None, help="continue this campaign run after a crash")
    r.add_argument("--drop-check", action="append", default=[], metavar="NAME",
                   help="operator decision to drop a requested check this machine cannot support (recorded)")
    r.add_argument("--watchdog-dir", default=os.environ.get(WATCHDOG_DIR_ENV),
                   help="state folder of the running watchdog service (or %s)" % WATCHDOG_DIR_ENV)
    r.add_argument("--detach", action="store_true", help="leave the terminal; closing it never stops the campaign")
    r.add_argument("--dry-run", action="store_true", help="check every plan, server and the guard; start nothing")
    r.add_argument("--start-at", type=int, default=None, metavar="N", help="begin at step N (1 based)")
    s = sub.add_parser("status", help="show the latest campaign status")
    s.add_argument("--sandbox", default=None)
    return p


def _log(msg):
    print("[%s] campaign: %s" % (time.strftime("%H:%M:%S"), msg), flush=True)



def _caller_cwd():
    # type: () -> str
    """The folder the user ran alems from: scripts/alems cd's into the platform folder first."""
    return os.environ.get("ALEMS_CALLER_CWD") or os.getcwd()

def _art_dir(sandbox):
    # type: (str) -> str
    return os.path.join(os.path.realpath(sandbox), "artifacts", "campaign")


def gpu_processes():
    # type: () -> Tuple[bool, List[Dict[str, Any]]]
    """(enumerable, other users' GPU processes) from nvidia-smi; not enumerable when the tool fails."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,process_name", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False, []
    if out.returncode != 0:
        return False, []
    foreign = []
    for line in out.stdout.strip().splitlines():
        pid, _, name = line.partition(",")
        uid = _uid_of(int(pid.strip())) if pid.strip().isdigit() else None
        if uid is None or uid != os.getuid():   # an unreadable owner is treated as another user's work
            foreign.append({"pid": pid.strip(), "name": name.strip(), "uid": uid})
    return True, foreign


def _uid_of(pid):
    # type: (int) -> Optional[int]
    try:
        return os.stat("/proc/%d" % pid).st_uid
    except OSError:
        return None


def _machine_caps(client):
    # type: (Any) -> frozenset
    """Capabilities this machine offers the checks right now."""
    caps = set()
    if client.available():
        caps.add("watchdog")
    if gpu_processes()[0]:
        caps.add("gpu_process_list")
    return frozenset(caps)


def _detach():
    # type: () -> None
    """Double fork and new session: the campaign survives the terminal closing (Linux and macOS)."""
    if os.fork() > 0:
        os._exit(0)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)


def _store_writer_factory():
    """Writer factory for the sandbox store (through the store resolver and the store writer), or None."""
    try:
        from core.storage import open_writer
        from core.storage.resolver import resolve_store
        store = resolve_store()
        return store, (lambda: open_writer(store))
    except Exception as e:
        _log("store not available (%s); events stay in the journal" % e)
        return None, None


def _build(a, sandbox):
    """Assemble the runner and everything it needs; returns (runner, lock) or raises SystemExit."""
    from core.campaign import checks as ck, campaign_file as cf, heartbeats as hb
    from core.campaign.completion import SessionState
    from core.campaign.journal import Journal
    from core.campaign.lock import LockHeld, MachineLock
    from core.campaign.retries import RetryBook
    from core.campaign.runner import CampaignRunner
    from core.campaign.server import HttpServerProbe, NoLifecycle
    from core.campaign.store import CampaignStore
    from core.campaign.watchdog_client import FileWatchdogClient

    try:
        cfg = cf.load_campaign(os.path.join(_caller_cwd(), a.campaign_file), sandbox)
    except cf.CampaignFileError as e:
        raise SystemExit("campaign refused: %s" % e)
    if getattr(a, "dry_run", False):
        raise SystemExit(_dry_run(cfg))   # before the lock: a dry run never holds the machine
    skipped = _apply_start_at(cfg, getattr(a, "start_at", None))
    if skipped:
        _log("--start-at %s: skipping %s" % (a.start_at, ", ".join(skipped)))
    client = _make_client(a, cfg)   # settings.guard: heatguard (default), watchdog, none
    plat = ck.current_platform()
    checks, refusals = ck.build_checks(["thermal"] + cfg["checks"], plat, _machine_caps(client), tuple(a.drop_check))
    if refusals:
        raise SystemExit("campaign refused: %s" % "; ".join(refusals))
    lock = MachineLock()
    try:
        lock.acquire("alems campaign run %s" % cfg["campaign"])
    except LockHeld as e:
        raise SystemExit("campaign refused: %s" % e)
    run_id = a.run_id or "%s-%s-%s" % (cfg["campaign"], time.strftime("%Y%m%dT%H%M%S"), uuid.uuid4().hex[:6])
    art = _art_dir(sandbox)
    snap_dir = os.path.join(art, run_id, "snapshot")
    if hasattr(client, "log_dir"):
        client.log_dir = os.path.join(art, run_id)   # workload_output.log, appended per start
    manifest = _snapshot(cf, cfg, snap_dir, a, plat)
    journal = Journal(os.path.join(art, "%s.jsonl" % run_id), run_id)
    store_path, factory = _store_writer_factory()
    store = CampaignStore(factory) if factory else None
    probe = HttpServerProbe(cfg["settings"].get("server_url", "http://127.0.0.1:8000"))
    ctx = _context(ck, hb, cfg, plat, client, probe, art)
    status_path = os.path.join(art, "%s.status.json" % run_id)
    runner = CampaignRunner(cfg, journal, client, checks, ctx, SessionState(store_path) if store_path else None,
                            lifecycle=NoLifecycle(probe), store=store,
                            retry=RetryBook(cfg["retries"]["per_plan"], cfg["retries"]["per_campaign"],
                                            cfg["thermal"].get("max_interruptions"), cfg["thermal"].get("max_elapsed_h")),
                            child_env=lock.child_env(), status_writer=lambda st: hb.atomic_write_json(status_path, st),
                            inputs_changed=lambda: cf.changed_inputs(manifest), log=_log, sandbox=sandbox)
    _record_run(journal, store, cfg, run_id, snap_dir, manifest, a, lock)
    return runner, lock


def _context(ck, hb, cfg, plat, client, probe, art):
    """Check context with the real readers of this machine."""
    return ck.CheckContext(platform=plat, settings=cfg["settings"], expected_model=_expected_model(cfg), readers={
        "memory": ck.read_memory, "watchdog_status": client.status, "server_answers": probe.answers,
        "gpu_processes": gpu_processes, "progress_heartbeat": hb.progress_reader(art),
        "recorder_heartbeat": hb.recorder_reader(art)})


def _snapshot(cf, cfg, snap_dir, a, plat):
    """New run: write the snapshot. Continued run: refuse if any input changed since it."""
    path = os.path.join(snap_dir, "manifest.json")
    if a.run_id and os.path.isfile(path):
        with open(path) as f:
            manifest = json.load(f)
        changed = cf.changed_inputs(manifest)
        if changed:
            raise SystemExit("campaign refused: inputs changed since run %s started: %s" % (a.run_id, ", ".join(changed)))
        return manifest
    rev = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                         cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip() or None
    return cf.make_snapshot(cfg, snap_dir, extra={"software_revision": rev, "platform": plat,
                                                  "python": platform.python_version()})


def _expected_model(cfg):
    servers = [s for s in cfg["steps"] if s["kind"] == "server"]
    return servers[-1]["model"] if servers else cfg["settings"].get("expected_model")


def _record_run(journal, store, cfg, run_id, snap_dir, manifest, a, lock):
    """Journal the run start (with dropped checks and a dead previous lock holder) and create the run row."""
    journal.append("campaign_start", campaign=cfg["campaign"], definition_sha256=cfg["definition_sha256"],
                   dropped_checks=a.drop_check, previous_lock_holder=lock.previous, continued=bool(a.run_id))
    if store is None:
        return
    try:
        store.upsert_run({"campaign_run_id": run_id, "campaign_name": cfg["campaign"],
                          "definition_sha256": cfg["definition_sha256"], "snapshot_path": snap_dir,
                          "snapshot_sha256": None, "machine_profile": cfg["machine_profile"], "protection_status": None,
                          "dropped_checks_json": json.dumps(a.drop_check), "flags_json": None,
                          "start_wall_ns": time.time_ns(), "end_wall_ns": None, "final_state": "running"})
    except Exception as e:
        _log("store row not written yet (%s); the journal keeps the run" % e)


def cmd_status(a):
    # type: (Any) -> int
    """Print the newest status file and the last journal lines."""
    art = _art_dir(a.sandbox or _caller_cwd())
    files = sorted(glob.glob(os.path.join(art, "*.status.json")), key=os.path.getmtime)
    if not files:
        print("no campaign status in %s" % art)
        return 0
    print(open(files[-1]).read())
    journal = files[-1].replace(".status.json", ".jsonl")
    if os.path.exists(journal):
        print("last events:")
        for line in open(journal).read().splitlines()[-5:]:
            print(" ", line)
    return 0


def main(argv=None):
    # type: (Optional[List[str]]) -> int
    """Entry point for `alems campaign`."""
    a = _parser().parse_args(argv)
    if a.action == "status":
        return cmd_status(a)
    if a.action != "run":
        _parser().print_help()
        return 2
    sandbox = a.sandbox or _caller_cwd()
    runner, lock = _build(a, sandbox)
    if a.detach:
        _log("detaching; status: alems campaign status --sandbox %s" % sandbox)
        _detach()
        lock.refresh_holder()   # children are let through only while the recorded holder is alive
    try:
        state = runner.run()
    finally:
        lock.release()
    return {"done": 0, "paused_for_review": 3}.get(state, 1)


def handle_campaign(argv):
    # type: (List[str]) -> int
    """CLI entry for the command table in core/cli/main.py; returns a process exit code."""
    return main(argv)


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------------------
# Guard selection (spec 46.12): heatguard by default; the file watchdog kept for
# older campaigns; none only for tests and never where heatguard requires a guard.
# ---------------------------------------------------------------------------
GUARDS = ("heatguard", "watchdog", "none")
HEATGUARD_PIN = "heatguard>=0.4.0.dev10"


def _make_client(a, cfg):
    # type: (Any, Dict[str, Any]) -> Any
    """Build the workload client named by settings.guard, or refuse with the fix."""
    from core.campaign.watchdog_client import FileWatchdogClient, HeatguardClient
    guard = (cfg.get("settings") or {}).get("guard", "heatguard")
    if guard not in GUARDS:
        raise SystemExit("campaign refused: settings.guard must be one of %s" % ", ".join(GUARDS))
    if guard == "watchdog":
        return _file_watchdog(a, FileWatchdogClient)
    if guard == "none":
        if _guard_required():
            raise SystemExit("campaign refused: guard: none is not allowed on this machine")
        _log("WARNING: settings.guard is none: plans run with no thermal guard (tests only)")
        return HeatguardClient(guard_off=True)
    client = HeatguardClient()
    client.overrides = dict((cfg.get("settings") or {}).get("heatguard_overrides") or {})
    if client.overrides:
        _log("WARNING: heatguard_overrides %s: test levels, not for paper data" % client.overrides)
    if not client.available():
        raise SystemExit("campaign refused: settings.guard is heatguard but heatguard is not installed; "
                         "pip install '%s'" % HEATGUARD_PIN)
    _log("guard: heatguard levels %s" % _heatguard_levels())
    return client


def _file_watchdog(a, cls):
    # type: (Any, Any) -> Any
    """The original watchdog path, unchanged."""
    if not a.watchdog_dir:
        raise SystemExit("campaign refused: no watchdog state folder (--watchdog-dir or %s)" % WATCHDOG_DIR_ENV)
    client = cls(os.path.expanduser(a.watchdog_dir))
    if not client.available():
        raise SystemExit("campaign refused: no workload watchdog is running in %s; start the watchdog service first"
                         % a.watchdog_dir)
    return client


def _heatguard_levels():
    # type: () -> Any
    """heatguard's own levels for this machine, with provenance; None when unreadable."""
    try:
        from heatguard import api
        return api.levels()
    except Exception as e:  # logged; the run itself still uses heatguard's defaults
        _log("heatguard levels unavailable: %s" % e)
        return None


def _guard_required():
    # type: () -> bool
    """GB10 always needs a guard (it powers off near 95 C). Unknown platform: fail closed."""
    levels = _heatguard_levels()
    if not isinstance(levels, dict):
        return True
    return "gb10" in str(levels.get("platform", "")).lower()


# ---------------------------------------------------------------------------
# --dry-run and --start-at (spec 46.12 §3.7). The dry run checks everything a
# run would need and starts nothing: no lock taken, no store writes, no server.
# ---------------------------------------------------------------------------
import subprocess as _sp
import sys as _sys


def _dry_guard(cfg):
    # type: (Dict[str, Any]) -> List[tuple]
    """(ok, line) for the guard: installed, platform known, start cap present."""
    guard = (cfg.get("settings") or {}).get("guard", "heatguard")
    if guard != "heatguard":
        return [(guard in GUARDS, "guard: %s" % guard)]
    from core.campaign.watchdog_client import HeatguardClient
    if not HeatguardClient().available():
        return [(False, "guard: heatguard not installed (pip install '%s')" % HEATGUARD_PIN)]
    lv = _heatguard_levels() or {}
    known = lv.get("platform") not in (None, "generic") and lv.get("start_cap_c") is not None
    allow = bool(((cfg.get("settings") or {}).get("heatguard_overrides") or {}).get("allow_provisional"))
    if lv.get("provisional") and not allow:
        return [(False, "guard: heatguard profile %s is provisional; heatguard will refuse "
                        "(set heatguard_overrides.allow_provisional for tests)" % lv.get("platform"))]
    why = "" if known else "  <- install the heatguard platform package for this machine"
    return [(known, "guard: heatguard platform %s stop %s ceiling %s start cap %s%s"
             % (lv.get("platform"), lv.get("stop_c"), lv.get("hard_ceiling_c"), lv.get("start_cap_c"), why))]


def _dry_step(step):
    # type: (Dict[str, Any]) -> tuple
    """(ok, line) for one step. Plans are checked by the sequencer's own dry run."""
    kind = step["kind"]
    if kind == "plan":
        p = _sp.run([_sys.executable, "-m", "core.cli.main", "sequence", step["plan"], "--dry-run"],
                    stdout=_sp.PIPE, stderr=_sp.STDOUT, universal_newlines=True)
        last = (p.stdout.strip().splitlines() or ["(no output)"])[-1]
        return p.returncode == 0, "%s plan %s: %s" % (step["step_id"], step["plan_given"], last)
    if kind == "server":
        return True, "%s server %s %s (checked or started at run time)" % (step["step_id"], step["engine"], step["model"])
    if kind == "calibrate_gate":
        return True, "%s calibrate_gate settle %ss measure %ss" % (step["step_id"], step["settle_s"], step["measure_s"])
    return True, "%s wait %s" % (step["step_id"], step.get("seconds") or "until checks")


def _dry_run(cfg):
    # type: (Dict[str, Any]) -> int
    """Print one OK/FAIL line per check; return 0 when all pass, else 2. Starts nothing."""
    from core.campaign.lock import MachineLock
    results = _dry_guard(cfg) + [_dry_step(s) for s in cfg["steps"]]
    holder = MachineLock().read_holder()
    results.append((True, "machine lock: last holder %s (taken only at run time)" % (holder or "none")))
    for ok, line in results:
        _log("%s  %s" % ("OK  " if ok else "FAIL", line))
    bad = sum(1 for ok, _ in results if not ok)
    _log("dry run: %s" % ("all OK, nothing started" if not bad else "%d FAIL, nothing started" % bad))
    return 0 if not bad else 2


def _apply_start_at(cfg, n):
    # type: (Dict[str, Any], Optional[int]) -> List[str]
    """Drop steps before step n (1 based). Returns the skipped step ids for the log."""
    if not n:
        return []
    if n < 1 or n > len(cfg["steps"]):
        raise SystemExit("campaign refused: --start-at %s is outside 1..%d" % (n, len(cfg["steps"])))
    skipped = [s["step_id"] for s in cfg["steps"][:n - 1]]
    cfg["steps"] = cfg["steps"][n - 1:]
    return skipped
