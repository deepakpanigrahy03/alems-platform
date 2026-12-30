"""
core/database/repositories/power_rails.py

Repository methods for power rail schema (v57-v60).
All methods PAC-2 compliant: caller wraps in try/except.

Tables written:
    power_rail_samples   — high-frequency power time series
    run_power_limits     — not written since 2026-12-30; holds channel readings (power*_input), not limits
    run_power_caps       — once-per-run configured limits (power*_cap) and hardware ceilings (power*_max)
    run_power_channel_readings — once-per-run live power on each limit channel (power*_input)
    power_limit_events   — mid-run limit change events (rare)
"""

from __future__ import annotations

import logging
from typing import Dict, List

logger = logging.getLogger(__name__)


def insert_power_rail_samples(conn, run_id: int, samples) -> int:
    """
    Insert PowerRailSample list into power_rail_samples.
    Returns number of rows inserted.

    Args:
        conn:    sqlite3 connection
        run_id:  current run id
        samples: List[PowerRailSample] from PowerRailSampler.stop()
    """
    if not samples:
        return 0
    rows = [
        (run_id, s.timestamp_ns, s.interval_ns, s.rail_id, s.power_mw)
        for s in samples
    ]
    conn.executemany(
        """INSERT INTO power_rail_samples
           (run_id, timestamp_ns, interval_ns, rail_id, power_mw)
           VALUES (?, ?, ?, ?, ?)""",
        rows,
    )
    logger.debug("insert_power_rail_samples: %d rows for run %d", len(rows), run_id)
    return len(rows)


def insert_run_power_limits(conn, run_id: int, limits_snapshot: Dict[int, float]) -> int:
    """
    Insert power limits snapshot into run_power_limits.
    limits_snapshot: {limit_id -> value_mw}
    Returns number of rows inserted.
    """
    if not limits_snapshot:
        return 0
    rows = [(run_id, limit_id, value_mw) for limit_id, value_mw in limits_snapshot.items()]
    conn.executemany(
        """INSERT OR IGNORE INTO run_power_limits (run_id, limit_id, value_mw)
           VALUES (?, ?, ?)""",
        rows,
    )
    logger.debug("insert_run_power_limits: %d rows for run %d", len(rows), run_id)
    return len(rows)


def insert_run_power_caps(conn, run_id: int, caps: Dict[int, tuple]) -> int:
    """
    Insert the configured limits and hardware ceilings of one run into run_power_caps.

    Args:
        conn:    sqlite3 connection (repository layer, EEI-2).
        run_id:  current run id.
        caps:    {limit_id -> (cap_mw, max_mw, source)}; a None value stays NULL (MIC: missing is never 0).

    Returns:
        Number of rows written.
    """
    if not caps:
        return 0
    rows = [(run_id, lid, cap, ceiling, src) for lid, (cap, ceiling, src) in caps.items()]
    # Two writers can reach the same run (the sampler and the SPBM ETL): the upsert only fills values that are
    # still missing, so neither writer overwrites what the other recorded.
    conn.executemany(
        """INSERT INTO run_power_caps (run_id, limit_id, cap_mw, max_mw, source) VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(run_id, limit_id) DO UPDATE SET
               cap_mw = COALESCE(run_power_caps.cap_mw, excluded.cap_mw),
               max_mw = COALESCE(run_power_caps.max_mw, excluded.max_mw),
               source = COALESCE(run_power_caps.source, excluded.source)""",
        rows,
    )
    logger.debug("insert_run_power_caps: %d rows for run %d", len(rows), run_id)
    return len(rows)


def insert_run_power_channel_readings(conn, run_id: int, readings: Dict[int, tuple]) -> int:
    """
    Insert the live power on each limit channel (power*_input), read once at run start.

    Args:
        conn:      sqlite3 connection (repository layer, EEI-2).
        run_id:    current run id.
        readings:  {limit_id -> (value_mw, read_at_ns)}.

    Returns:
        Number of rows written.
    """
    if not readings:
        return 0
    rows = [(run_id, lid, v, t) for lid, (v, t) in readings.items()]
    conn.executemany(
        """INSERT OR IGNORE INTO run_power_channel_readings (run_id, limit_id, value_mw, read_at_ns)
           VALUES (?, ?, ?, ?)""",
        rows,
    )
    logger.debug("insert_run_power_channel_readings: %d rows for run %d", len(rows), run_id)
    return len(rows)


def insert_power_limit_event(
    conn,
    run_id: int,
    timestamp_ns: int,
    limit_id: int,
    old_value_mw,
    new_value_mw: float,
) -> None:
    """
    Insert a single mid-run limit change event.
    old_value_mw may be None if limit was not previously read.
    """
    conn.execute(
        """INSERT INTO power_limit_events
           (run_id, timestamp_ns, limit_id, old_value_mw, new_value_mw)
           VALUES (?, ?, ?, ?, ?)""",
        (run_id, timestamp_ns, limit_id, old_value_mw, new_value_mw),
    )
    logger.debug(
        "insert_power_limit_event: run %d limit %d %.1f->%.1f mW",
        run_id, limit_id, old_value_mw or 0, new_value_mw,
    )
