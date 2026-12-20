"""46.18: close goal attempts left 'running' by an interrupted run.

When the sequencer resumes after a heat stop, sensor loss, crash or kill, no
worker is alive (the resume holds the lock), so every goal_attempt still in
status 'running' was cut off. It becomes status 'cancelled' with abort_reason
set. outcome and run_id keep their start placeholders and carry no meaning
once abort_reason is set; analysis reads v_goal_attempt, which excludes them.
"""
from datetime import datetime, timezone

ABORT_REASONS = ("heat_stop", "sensor_loss", "crash", "killed")


def reason_from(resume_reason):
    """Map the sequencer's resume facts to an abort_reason."""
    text = " ".join(str(v) for v in (resume_reason or {}).values()).lower()
    if "heat" in text:
        return "heat_stop"
    if "sensor" in text:
        return "sensor_loss"
    if "kill" in text or "keyboard" in text or "sigterm" in text:
        return "killed"
    return "crash"


def abort_running_attempts(conn, abort_reason):
    """Mark every running goal_attempt as cancelled with abort_reason. Returns the count."""
    if abort_reason not in ABORT_REASONS:
        raise ValueError("abort_reason must be one of %s" % (ABORT_REASONS,))
    now = datetime.now(timezone.utc).isoformat(sep=" ", timespec="seconds")
    cur = conn.execute(
        "UPDATE goal_attempt SET status = 'cancelled', abort_reason = ?, "
        "finished_at = COALESCE(finished_at, ?), updated_at = ? WHERE status = 'running'",
        (abort_reason, now, now))
    conn.commit()
    return cur.rowcount


def store_connection(store):
    """The sequencer store's sqlite connection, or None."""
    for name in ("conn", "_conn", "connection", "_connection", "db"):
        c = getattr(store, name, None)
        if c is not None and hasattr(c, "execute"):
            return c
    return None
