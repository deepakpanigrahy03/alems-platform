-- migrations/schema/v142_campaign_runs_events.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1).
-- Campaign runner records. campaign_runs: one row per run of a campaign file (definition
-- hash, input snapshot, machine profile, protection status, final state). campaign_events:
-- every interruption and orchestration decision, ingested idempotently from the campaign
-- journal and keyed by (campaign_run_id, seq). Watchdog events keep their own identity
-- (watchdog_id, watchdog_seq) and are linked, not renumbered. Missing values are NULL.
-- Growth: a few hundred event rows per campaign run; nothing is deleted by code.
-- Matching CREATE in core/database/schema.py (SC-2).

CREATE TABLE IF NOT EXISTS campaign_runs (
    campaign_run_id      TEXT    PRIMARY KEY,
    campaign_name        TEXT    NOT NULL,
    definition_sha256    TEXT    NOT NULL,     -- hash of the resolved campaign definition
    snapshot_path        TEXT,                 -- folder with copies and hashes of every input file
    snapshot_sha256      TEXT,
    machine_profile      TEXT    NOT NULL,     -- logical profile name, never a hostname
    protection_status    TEXT,                 -- watchdog profile status at start (validated, provisional, ...)
    dropped_checks_json  TEXT,                 -- checks the operator dropped explicitly
    flags_json           TEXT,                 -- data-quality flags, e.g. measurement_degraded
    start_wall_ns        INTEGER NOT NULL,
    end_wall_ns          INTEGER,
    final_state          TEXT                  -- running | done | stopped | paused_for_review
);

CREATE TABLE IF NOT EXISTS campaign_events (
    campaign_run_id  TEXT    NOT NULL,
    seq              INTEGER NOT NULL,         -- campaign journal sequence number
    step_id          TEXT,
    kind             TEXT    NOT NULL,         -- journal event kind
    check_name       TEXT,
    reason           TEXT,
    raw_json         TEXT,                     -- raw readings and remaining journal fields
    initiated_by     TEXT,                     -- watchdog_thermal | memory | stall | server | operator | campaign_end | external_*
    exit_status      INTEGER,
    session_id       INTEGER,                  -- sequencer session
    attempt_id       INTEGER,                  -- sequencer attempt
    watchdog_id      TEXT,                     -- linked watchdog event identity
    watchdog_seq     INTEGER,
    command_id       TEXT,                     -- runner-watchdog command
    mono_ns          INTEGER,
    wall_ns          INTEGER,
    PRIMARY KEY (campaign_run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_campaign_events_kind ON campaign_events(campaign_run_id, kind);
