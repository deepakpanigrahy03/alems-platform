-- v153 (46.19 B30): configured power limits and limit channel readings, once per run.
-- run_power_limits held the live reading of each limit channel (power*_input), not the limit; it is kept as
-- recorded and no longer written. DDL only (MSC-4); text identical to schema.py (SC-2).
CREATE TABLE IF NOT EXISTS run_power_caps (
    run_id    INTEGER NOT NULL,
    limit_id  INTEGER NOT NULL REFERENCES power_limits(limit_id),
    cap_mw    REAL,
    max_mw    REAL,
    source    TEXT,
    PRIMARY KEY (run_id, limit_id)
);
CREATE TABLE IF NOT EXISTS run_power_channel_readings (
    run_id      INTEGER NOT NULL,
    limit_id    INTEGER NOT NULL REFERENCES power_limits(limit_id),
    value_mw    REAL NOT NULL,
    read_at_ns  INTEGER,
    PRIMARY KEY (run_id, limit_id)
);
