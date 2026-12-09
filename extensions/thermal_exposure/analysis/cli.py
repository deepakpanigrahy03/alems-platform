"""
Command line for the offline thermal analysis.

  thermal_analysis.py calibrate  --config <yaml> --store <recording store> --out <analysis store> [--sessions 15,16]
  thermal_analysis.py exposure   --config <yaml> --store <recording store> --out <analysis store> --sessions ...
  thermal_analysis.py historical --store <old store> --out <analysis store> --name <label> [--rails 8]

The recording store is snapshotted first (SQLite backup into --scratch); only the snapshot is read.
"""
import argparse
import logging
import os
import sys

import yaml

from . import ANALYSIS_VERSION
from . import calibration as C
from . import exposure_run as XR
from . import historical as H
from . import report as R
from . import store as ST


def _load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _sessions(con, arg, plugin):
    if arg:
        return [int(x) for x in arg.split(",") if x.strip()]
    return [r[0] for r in con.execute("SELECT session_id FROM te_session WHERE pacing_plugin=? AND status='closed' "
                                      "ORDER BY session_id", (plugin,))]


def main(argv=None):
    p = argparse.ArgumentParser(prog="thermal_analysis")
    p.add_argument("step", choices=["calibrate", "exposure", "historical"])
    p.add_argument("--config")
    p.add_argument("--store", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--sessions")
    p.add_argument("--scratch", default=None)
    p.add_argument("--allow-live", action="store_true", help="snapshot a store that is still being written")
    p.add_argument("--frozen", action="store_true",
                   help="read a store that is not being written (an earlier snapshot) directly: no copy, no "
                        "quick_check; its sha256 is still recorded")
    p.add_argument("--report", default=None, help="Markdown file for the G3 summary (calibrate)")
    p.add_argument("--name", default=None, help="label of an old store (historical)")
    p.add_argument("--rails", default="", help="rail ids summed for run energy (historical)")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    scratch = a.scratch or os.path.join(os.path.dirname(os.path.abspath(a.out)), "snapshots")
    if a.frozen:
        snap, digest = ST.frozen_source(a.store)
    else:
        snap, digest = ST.snapshot(a.store, scratch, a.allow_live)
    src = ST.open_snapshot(snap)
    out = ST.open_analysis_store(a.out)
    cfg = _load_yaml(a.config) if a.config else {}
    status, rid = "failed", None
    try:
        if a.step == "historical":
            rid = ST.start_run(out, "historical", ANALYSIS_VERSION, {"rails": a.rails}, a.store, digest)
            rails = [int(x) for x in a.rails.split(",") if x]
            H.within_run(src, out, rid, a.name or os.path.basename(a.store), rails)
            H.sensor_choice(src, out, rid, a.name or os.path.basename(a.store))
        else:
            profile = _load_yaml(cfg["machine_profile_file"])
            plugin = "calibration_steps" if a.step == "calibrate" else None
            sessions = _sessions(src, a.sessions, plugin) if plugin else [int(x) for x in a.sessions.split(",")]
            logging.info("%s: %d sessions %s", a.step, len(sessions), sessions)
            rid = ST.start_run(out, "calibration" if a.step == "calibrate" else "exposure", ANALYSIS_VERSION, cfg,
                               a.store, digest, sessions, cfg.get("seed"))
            if a.step == "calibrate":
                C.calibrate(src, out, rid, sessions, cfg, profile)
                text = R.g3_summary(out, rid, cfg)
                path = a.report or os.path.join(os.path.dirname(os.path.abspath(a.out)), "g3_summary_run%d.md" % rid)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                logging.info("G3 summary written to %s", path)
            else:
                XR.run_exposure(src, out, rid, sessions, cfg, profile)
        status = "done"
    finally:
        if rid is not None:
            ST.finish_run(out, rid, status)
        logging.info("analysis run %s %s; results in %s", rid, status, a.out)
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
