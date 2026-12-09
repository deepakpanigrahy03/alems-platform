"""
Snapshot of a recording store, and the analysis store.

Recording store: copied with the SQLite online backup method into a scratch
folder (one consistent copy, committed WAL changes included), checked with
quick_check, and opened read-only. The original's size and modification time
are compared before and after; the original is never opened for writing.

Analysis store: a separate SQLite file holding derived results only. Its
tables are created here from ANALYSIS_DDL (versioned with ANALYSIS_SCHEMA_VERSION);
it is not a recording store, so the recording-store migration tool does not
manage it.
"""
import datetime
import hashlib
import json
import logging
import os
import sqlite3
import time

log = logging.getLogger(__name__)

ANALYSIS_SCHEMA_VERSION = 3
# Schema history of the analysis store (created here; not applied by the migration tool):
#   1  calibration, exposure, bootstrap and historical result tables
#   2  per result: seconds of temperature and power from the recorder, from per-run samples and still missing;
#      fill status and clock offset; goal unit per_completed_goal (success = completed until rescored)
#   3  te_block_result: exposure and energy over a whole block of back-to-back sessions (additive: a version 2
#      store is upgraded in place)

ANALYSIS_DDL = """
CREATE TABLE IF NOT EXISTS te_analysis_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS te_analysis_run (
    analysis_run_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    step                TEXT NOT NULL CHECK(step IN ('calibration', 'exposure', 'historical')),
    code_version        TEXT NOT NULL,
    config_sha256       TEXT NOT NULL,
    config_json         TEXT NOT NULL,
    source_store        TEXT NOT NULL,
    source_snapshot_sha256 TEXT,
    source_session_ids  TEXT,
    seed                INTEGER,
    started_utc         TEXT NOT NULL,
    finished_utc        TEXT,
    status              TEXT NOT NULL CHECK(status IN ('running', 'done', 'failed')),
    note                TEXT
);
CREATE TABLE IF NOT EXISTS te_method (
    method_id   TEXT PRIMARY KEY,
    version     TEXT NOT NULL,
    description TEXT NOT NULL,
    parameters  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS te_calibration_step (
    analysis_run_id     INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    session_id          INTEGER NOT NULL,
    span_id             TEXT,
    run_id              INTEGER,
    channel_name        TEXT NOT NULL,
    level               REAL,
    cycle               INTEGER,
    hold_start_ns       INTEGER NOT NULL,
    hold_end_ns         INTEGER NOT NULL,
    hold_s              REAL NOT NULL,
    baseline_power_w    REAL,
    step_power_w        REAL,
    power_spread_rel    REAL,
    completion_tokens   INTEGER,
    expected_tokens     INTEGER,
    token_check         TEXT NOT NULL CHECK(token_check IN ('pass', 'fail', 'unknown')),
    steady_power        TEXT NOT NULL CHECK(steady_power IN ('pass', 'fail', 'unknown')),
    settled             TEXT NOT NULL CHECK(settled IN ('pass', 'fail', 'unknown')),
    settled_at_s        REAL,
    coverage            REAL,
    coverage_check      TEXT NOT NULL CHECK(coverage_check IN ('pass', 'fail', 'unknown')),
    fit_input           TEXT NOT NULL CHECK(fit_input IN ('constant_step', 'power_trace', 'excluded')),
    main_change         TEXT NOT NULL CHECK(main_change IN ('pass', 'fail', 'unknown')),
    cooling_s           REAL,
    reasons             TEXT,
    method_id           TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS te_calibration (
    analysis_run_id     INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    machine_profile     TEXT NOT NULL,
    sensor_name         TEXT NOT NULL,
    channel_name        TEXT NOT NULL,
    fit_input           TEXT NOT NULL CHECK(fit_input IN ('constant_step', 'power_trace', 'cooling')),
    scope               TEXT NOT NULL,
    model_terms         INTEGER NOT NULL CHECK(model_terms IN (1, 2)),
    n_steps             INTEGER NOT NULL,
    r_c_per_w           REAL, r_lo REAL, r_hi REAL,
    tau1_s              REAL, tau1_lo REAL, tau1_hi REAL,
    r2_c_per_w          REAL, tau2_s REAL,
    final_rise_c        REAL,
    excitation_check    TEXT CHECK(excitation_check IS NULL OR excitation_check IN ('pass', 'fail')),
    fit_rmse_c          REAL,
    heldout_rmse_rel    REAL,
    heldout_integral_rel REAL,
    residual_lag1_acf   REAL,
    residual_trend_c_per_min REAL,
    model_case          TEXT,
    superposition       TEXT,
    method_id           TEXT NOT NULL,
    note                TEXT
);
CREATE TABLE IF NOT EXISTS te_calibration_output (
    analysis_run_id INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    machine_profile TEXT NOT NULL,
    name            TEXT NOT NULL,
    subject         TEXT,
    value           REAL,
    unit            TEXT,
    evidence        TEXT NOT NULL,
    note            TEXT
);
CREATE TABLE IF NOT EXISTS te_session_result (
    analysis_run_id INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    session_id      INTEGER NOT NULL,
    sensor_name     TEXT NOT NULL,
    ea_ev           REAL NOT NULL,
    channel_set     TEXT,
    energy_above_idle_j TEXT,
    t_idle_c        REAL,
    integral_rise_c_s REAL,
    tae_exact_s     REAL,
    tae_exact_trapz_s REAL,
    tae_energy_s    REAL,
    tae_2nd_s       REAL,
    tae_rest_s      REAL,
    coverage        REAL,
    gap_s           REAL,
    temp_from_session_s REAL,
    temp_from_run_s REAL,
    temp_missing_s  REAL,
    power_from_session_s REAL,
    power_from_run_s REAL,
    power_missing_s REAL,
    fill_status     TEXT,
    fill_offset_ms  REAL,
    complete        INTEGER NOT NULL CHECK(complete IN (0, 1)),
    successful_goals INTEGER,
    goals           INTEGER,
    model_case      TEXT,
    method_id       TEXT NOT NULL,
    note            TEXT
);
CREATE TABLE IF NOT EXISTS te_goal_result (
    analysis_run_id INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    session_id      INTEGER NOT NULL,
    goal_id         TEXT,
    workflow        TEXT,
    level           TEXT NOT NULL CHECK(level IN ('session', 'isolated_goal', 'model_attributed')),
    goal_group      TEXT CHECK(goal_group IS NULL OR goal_group IN ('A', 'B', 'C')),
    unit            TEXT NOT NULL CHECK(unit IN ('per_successful_goal', 'per_failed_goal', 'per_goal_slot', 'per_completed_goal')),
    sensor_name     TEXT NOT NULL,
    ea_ev           REAL NOT NULL,
    tae_exact_s     REAL,
    energy_above_idle_j REAL,
    temp_from_session_s REAL,
    temp_from_run_s REAL,
    temp_missing_s  REAL,
    success         INTEGER,
    available       INTEGER NOT NULL CHECK(available IN (0, 1)),
    reason          TEXT,
    method_id       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS te_bootstrap (
    analysis_run_id INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    name            TEXT NOT NULL,
    point           REAL,
    lower95         REAL,
    upper95         REAL,
    b               INTEGER NOT NULL,
    seed            INTEGER NOT NULL,
    resampling_unit TEXT NOT NULL,
    eligible_blocks INTEGER,
    eligible_goals  INTEGER,
    excluded        TEXT,
    method_id       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS te_block_result (
    analysis_run_id INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    block_name      TEXT NOT NULL,
    session_ids     TEXT NOT NULL,
    start_ns        INTEGER NOT NULL,
    end_ns          INTEGER NOT NULL,
    sensor_name     TEXT NOT NULL,
    ea_ev           REAL NOT NULL,
    t_idle_c        REAL,
    idle_mode       TEXT,
    energy_above_idle_j TEXT,
    r_e_c_s         REAL,
    integral_rise_c_s REAL,
    tae_exact_s     REAL,
    tae_exact_trapz_s REAL,
    tae_energy_s    REAL,
    tae_2nd_s       REAL,
    tae_rest_s      REAL,
    coverage        REAL,
    gap_s           REAL,
    temp_from_session_s REAL,
    temp_from_run_s REAL,
    temp_missing_s  REAL,
    fill_status     TEXT,
    complete        INTEGER NOT NULL CHECK(complete IN (0, 1)),
    goals           INTEGER,
    completed_goals INTEGER,
    method_id       TEXT NOT NULL,
    note            TEXT
);
CREATE TABLE IF NOT EXISTS te_historical_result (
    analysis_run_id INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    source_store    TEXT NOT NULL,
    run_id          INTEGER NOT NULL,
    workflow        TEXT,
    subject         TEXT NOT NULL,
    quantity        TEXT NOT NULL,
    value           REAL,
    unit            TEXT,
    label           TEXT NOT NULL,
    method_id       TEXT NOT NULL
);
"""


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def sha256_file(path, chunk=8 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _side_state(path):
    state = {}
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = path + suffix
        if os.path.exists(p):
            st = os.stat(p)
            state[suffix or "main"] = (st.st_size, int(st.st_mtime))
    return state


def snapshot(source, scratch_dir, allow_live=False):
    """Consistent read-only copy of a recording store; returns (path, sha256).

    A store being written changes size or time between two reads a few seconds
    apart; it is refused unless allow_live is set (the backup is still
    consistent, it only misses rows written after it starts).
    """
    if not os.path.exists(source):
        raise FileNotFoundError(source)
    if os.path.exists(source + "-journal"):
        raise RuntimeError("store has a -journal file (interrupted write): %s" % source)
    before = _side_state(source)
    time.sleep(2)
    if _side_state(source) != before and not allow_live:
        raise RuntimeError("store is being written; wait for the sequence to end or pass --allow-live")
    os.makedirs(scratch_dir, exist_ok=True)
    dest = os.path.join(scratch_dir, "snapshot_%s.db" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    log.info("snapshot %s -> %s", source, dest)
    src = sqlite3.connect("file:%s?mode=ro" % source, uri=True, timeout=30)
    dst = sqlite3.connect(dest)
    t0 = time.time()

    def progress(status, remaining, total):
        done = total - remaining
        log.info("  backup %d / %d pages (%.0f %%), %.0f s", done, total, 100.0 * done / max(total, 1), time.time() - t0)

    src.backup(dst, pages=65536, progress=progress)
    src.close()
    ok = dst.execute("PRAGMA quick_check").fetchone()[0]
    dst.close()
    if ok != "ok":
        raise RuntimeError("quick_check on the snapshot failed: %s" % ok)
    after = _side_state(source)
    if not allow_live and after.get("main") != before.get("main"):
        raise RuntimeError("original store changed during the snapshot")
    digest = sha256_file(dest)
    log.info("snapshot done, sha256 %s", digest[:16])
    return dest, digest


def open_snapshot(path):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    con.execute("PRAGMA query_only=1")
    return con


def open_analysis_store(path):
    con = sqlite3.connect(path)
    con.executescript(ANALYSIS_DDL)
    cur = con.execute("SELECT value FROM te_analysis_meta WHERE key='schema_version'").fetchone()
    if cur is None:
        con.execute("INSERT INTO te_analysis_meta VALUES ('schema_version', ?)", (str(ANALYSIS_SCHEMA_VERSION),))
    elif int(cur[0]) == 2 and ANALYSIS_SCHEMA_VERSION == 3:
        # additive upgrade: version 3 only adds te_block_result
        con.executescript(BLOCK_DDL)
        con.execute("UPDATE te_analysis_meta SET value='3' WHERE key='schema_version'")
        con.commit()
    elif int(cur[0]) != ANALYSIS_SCHEMA_VERSION:
        raise RuntimeError("analysis store schema %s, code expects %s" % (cur[0], ANALYSIS_SCHEMA_VERSION))
    con.commit()
    return con


def start_run(con, step, code_version, config, source_store, snapshot_sha, session_ids=None, seed=None):
    cfg = json.dumps(config, sort_keys=True, default=str)
    cur = con.execute(
        "INSERT INTO te_analysis_run (step, code_version, config_sha256, config_json, source_store, "
        "source_snapshot_sha256, source_session_ids, seed, started_utc, status) VALUES (?,?,?,?,?,?,?,?,?, 'running')",
        (step, code_version, hashlib.sha256(cfg.encode()).hexdigest(), cfg, source_store, snapshot_sha,
         json.dumps(session_ids) if session_ids is not None else None, seed, utc_now()))
    con.commit()
    return cur.lastrowid


def finish_run(con, run_id, status="done", note=None):
    con.execute("UPDATE te_analysis_run SET status=?, finished_utc=?, note=? WHERE analysis_run_id=?",
                (status, utc_now(), note, run_id))
    con.commit()


def register_method(con, method_id, version, description, parameters):
    con.execute("INSERT OR REPLACE INTO te_method VALUES (?,?,?,?)",
                (method_id, version, description, json.dumps(parameters, sort_keys=True)))


def insert(con, table, row):
    keys = list(row)
    con.execute("INSERT INTO %s (%s) VALUES (%s)" % (table, ",".join(keys), ",".join("?" * len(keys))),
                [row[k] for k in keys])


def frozen_source(path):
    """A store that is not being written, read in place: returns (path, sha256).

    Refuses a file with a -journal file, a non-empty -wal file, or whose size or time changes over 2 s.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    if os.path.exists(path + "-journal"):
        raise RuntimeError("store has a -journal file (interrupted write): %s" % path)
    wal = path + "-wal"
    if os.path.exists(wal) and os.path.getsize(wal) > 0:
        raise RuntimeError("store has a non-empty -wal file, so it may still be written: %s" % path)
    before = _side_state(path)
    time.sleep(2)
    if _side_state(path) != before:
        raise RuntimeError("store changed during the check; use a snapshot instead of --frozen: %s" % path)
    log.info("frozen store %s: computing sha256", path)
    digest = sha256_file(path)
    log.info("frozen store sha256 %s", digest[:16])
    return path, digest


BLOCK_DDL = """CREATE TABLE IF NOT EXISTS te_block_result (
    analysis_run_id INTEGER NOT NULL REFERENCES te_analysis_run(analysis_run_id),
    block_name      TEXT NOT NULL,
    session_ids     TEXT NOT NULL,
    start_ns        INTEGER NOT NULL,
    end_ns          INTEGER NOT NULL,
    sensor_name     TEXT NOT NULL,
    ea_ev           REAL NOT NULL,
    t_idle_c        REAL,
    idle_mode       TEXT,
    energy_above_idle_j TEXT,
    r_e_c_s         REAL,
    integral_rise_c_s REAL,
    tae_exact_s     REAL,
    tae_exact_trapz_s REAL,
    tae_energy_s    REAL,
    tae_2nd_s       REAL,
    tae_rest_s      REAL,
    coverage        REAL,
    gap_s           REAL,
    temp_from_session_s REAL,
    temp_from_run_s REAL,
    temp_missing_s  REAL,
    fill_status     TEXT,
    complete        INTEGER NOT NULL CHECK(complete IN (0, 1)),
    goals           INTEGER,
    completed_goals INTEGER,
    method_id       TEXT NOT NULL,
    note            TEXT
);
"""
