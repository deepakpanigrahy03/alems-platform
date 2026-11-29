"""
core/execution/campaign.py: campaigns, sessions and durable execution records.

A campaign is one run file run to completion, possibly over several commands
(resume). Its id is the experiments.group_id of every experiment row it creates.
Every physical goal execution has a row in run_executions (row_type 'goal'):
claimed before dispatch, saved when the goal row exists, decided (accept,
rerun, stop) after validity. With continuous recording, a campaign is cut into
sessions of session_goals planned goals; each session attempt has one row
(row_type 'session') that is closed only after its cooling tail and recording
close. Completion is decided from these rows, never from the ledger file.

Writes go through the store writer, one statement each (auto commit), always
outside measurement windows: the claim before a goal starts, save and decision
after it ends. One runner per campaign is enforced with an operating system
file lock, which the system releases if the process dies.
"""
import fcntl
import json
import os
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

GOAL, SESSION = "goal", "session"
CLAIMED, SAVED, DECIDED, INTERRUPTED = "claimed", "saved", "decided", "interrupted_unknown"
OPEN, CLOSED = "open", "closed"            # session row states
COLS = ("execution_key", "row_type", "campaign_id", "session_attempt_id", "session_index",
        "logical_goal_id", "rerun_index", "state", "goal_id", "decision", "validity_json",
        "kind", "file_sha256", "settings_json", "claimed_utc_ns", "saved_utc_ns", "decided_utc_ns")


class CampaignError(RuntimeError):
    """A campaign that cannot start or resume safely (lock held, file or settings changed)."""


def new_campaign_id(prefix="campaign"):
    # type: (str) -> str
    """Campaign id, also used as experiments.group_id: readable time plus a short random part."""
    return "%s_%s_%s" % (prefix, time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:6])


def execution_key(campaign_id, session_attempt_id, logical_goal_id, rerun_index):
    # type: (str, Optional[str], str, int) -> str
    """Unique key of one physical execution (a replayed session gets a new attempt id)."""
    return "|".join((campaign_id, session_attempt_id or "-", logical_goal_id, str(rerun_index)))


class CampaignLock(object):
    """One active runner per campaign: an exclusive, non-blocking flock on a lock file."""

    def __init__(self, folder, campaign_id):
        # type: (str, str) -> None
        self.path = os.path.join(folder, "%s.lock" % campaign_id)
        self._fh = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self._fh = open(self.path, "a")
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._fh.close()
            raise CampaignError("campaign %s is already running (lock %s)" % (os.path.basename(self.path)[:-5], self.path))
        return self

    def __exit__(self, *exc):
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)     # the system also releases it if the process dies
        self._fh.close()
        return False


def cut_sessions(logical_ids, session_goals, block_size=None, single_session=False):
    # type: (List[str], int, Optional[int], bool) -> List[List[str]]
    """
    Planned goals cut into sessions (continuous recording only).

    Retries and reruns stay with their goal, so only planned goals are counted.
    A counterbalanced schedule needs session_goals to be a whole number of blocks;
    a plan needing uninterrupted exposure keeps everything in one session.
    """
    if single_session or not logical_ids:
        return [list(logical_ids)]
    if block_size and session_goals % block_size:
        raise CampaignError("session_goals %d is not a whole number of blocks of %d" % (session_goals, block_size))
    return [list(logical_ids[i:i + session_goals]) for i in range(0, len(logical_ids), session_goals)]


class ExecutionStore(object):
    """run_executions through the store writer (writes) and a read connection (reads)."""

    def __init__(self, writer, read_conn):
        # type: (Any, Any) -> None
        """writer: an open writer with execute(), or a factory returning a writer to use in a with block."""
        self.writer, self.conn = writer, read_conn

    def _exec(self, sql, params):
        # type: (str, tuple) -> None
        """One auto-committed statement; a factory writer is opened and closed per statement."""
        if hasattr(self.writer, "execute"):
            self.writer.execute(sql, params)
            return
        with self.writer() as w:          # e.g. core.storage.open_writer(store): same rule as the safety guard
            w.execute(sql, params)

    def insert(self, row):
        # type: (Dict[str, Any]) -> None
        """INSERT OR IGNORE with an explicit column list; a retried claim never duplicates."""
        sql = "INSERT OR IGNORE INTO run_executions (%s) VALUES (%s)" % (", ".join(COLS), ", ".join("?" * len(COLS)))
        self._exec(sql, tuple(row.get(c) for c in COLS))

    def update(self, key, **values):
        # type: (str, Any) -> None
        """Set columns of one row by its key."""
        cols = sorted(values)
        sql = "UPDATE run_executions SET %s WHERE execution_key = ?" % ", ".join("%s = ?" % c for c in cols)
        self._exec(sql, tuple(values[c] for c in cols) + (key,))

    def rows(self, campaign_id):
        # type: (str) -> List[Dict[str, Any]]
        """All rows of a campaign in claim order."""
        cur = self.conn.execute("SELECT %s FROM run_executions WHERE campaign_id = ? ORDER BY claimed_utc_ns, execution_key"
                                % ", ".join(COLS), (campaign_id,))
        return [dict(zip(COLS, r)) for r in cur.fetchall()]


class Campaign(object):
    """Durable state of one campaign: claims, saves, decisions, sessions, frozen settings."""

    def __init__(self, store, campaign_id, kind, file_sha256, settings):
        # type: (ExecutionStore, str, Optional[str], str, Dict[str, Any]) -> None
        self.store, self.campaign_id, self.kind = store, campaign_id, kind
        self.file_sha256, self.settings = file_sha256, settings
        self.settings_json = json.dumps(settings, sort_keys=True)

    def check_resume(self):
        # type: () -> None
        """A resume must use the same file and the same resolved settings as the campaign's first row."""
        rows = self.store.rows(self.campaign_id)
        if not rows:
            return
        first = rows[0]
        if first["file_sha256"] != self.file_sha256:
            raise CampaignError("campaign %s: the run file changed since it started; use --new-campaign" % self.campaign_id)
        if first["settings_json"] != self.settings_json:
            raise CampaignError("campaign %s: run settings changed since it started (%s); use --new-campaign"
                                % (self.campaign_id, first["settings_json"]))

    def _row(self, row_type, key, **kw):
        # type: (str, str, Any) -> Dict[str, Any]
        base = {"execution_key": key, "row_type": row_type, "campaign_id": self.campaign_id, "kind": self.kind,
                "file_sha256": self.file_sha256, "settings_json": self.settings_json, "claimed_utc_ns": time.time_ns()}
        base.update(kw)
        return base

    def open_session(self, session_index):
        # type: (int) -> str
        """New session attempt id and its open row (before the recording opens)."""
        attempt = "s%d_%s" % (session_index, uuid.uuid4().hex[:8])
        self.store.insert(self._row(SESSION, execution_key(self.campaign_id, attempt, "session", 0),
                                    session_attempt_id=attempt, session_index=session_index,
                                    logical_goal_id="session", rerun_index=0, state=OPEN))
        return attempt

    def close_session(self, attempt):
        # type: (str) -> None
        """Mark a session attempt closed, only after its cooling tail and recording close."""
        self.store.update(execution_key(self.campaign_id, attempt, "session", 0), state=CLOSED, decided_utc_ns=time.time_ns())

    def claim(self, logical_goal_id, rerun_index, session_attempt_id=None, session_index=None):
        # type: (str, int, Optional[str], Optional[int]) -> str
        """Durable claim before dispatch; returns the execution key."""
        key = execution_key(self.campaign_id, session_attempt_id, logical_goal_id, rerun_index)
        self.store.insert(self._row(GOAL, key, session_attempt_id=session_attempt_id, session_index=session_index,
                                    logical_goal_id=logical_goal_id, rerun_index=rerun_index, state=CLAIMED))
        return key

    def saved(self, key, goal_id):
        # type: (str, Optional[int]) -> None
        """The goal row exists: record its id."""
        self.store.update(key, state=SAVED, goal_id=goal_id, saved_utc_ns=time.time_ns())

    def decide(self, key, decision, validity):
        # type: (str, str, Any) -> None
        """accept, rerun or stop, with the validity codes that led to it."""
        self.store.update(key, state=DECIDED, decision=decision, validity_json=json.dumps(validity, default=str),
                          decided_utc_ns=time.time_ns())


def reconcile(campaign, classify=None):
    # type: (Campaign, Optional[Any]) -> Dict[str, Any]
    """
    Restart bookkeeping, from the store alone.

    - a claim without a saved goal becomes interrupted_unknown (it may have run; a replay gets a new key);
    - a saved but undecided goal is decided now with classify(row) -> (decision, validity), if given;
    - with sessions: closed sessions are complete; any other session attempt is interrupted, and its
      session index is replayed from its first goal under a new attempt.

    Returns:
        {"done": logical ids whose last decision is accept or stop (outside interrupted sessions),
         "rerun_next": {logical id: next rerun index}, "complete_sessions": sorted indexes,
         "replay_sessions": sorted indexes, "decided_rows": rows decided (for the ledger)}
    """
    rows = campaign.store.rows(campaign.campaign_id)
    closed = {r["session_attempt_id"] for r in rows if r["row_type"] == SESSION and r["state"] == CLOSED}
    sessions = {r["session_attempt_id"]: r["session_index"] for r in rows if r["row_type"] == SESSION}
    complete = sorted({sessions[a] for a in closed})
    replay = sorted({i for a, i in sessions.items() if a not in closed and i not in complete})
    for r in rows:
        if r["row_type"] != GOAL:
            continue
        if r["state"] == CLAIMED:
            campaign.store.update(r["execution_key"], state=INTERRUPTED)
            r["state"] = INTERRUPTED
        elif r["state"] == SAVED and classify is not None:
            decision, validity = classify(r)
            campaign.decide(r["execution_key"], decision, validity)
            r.update(state=DECIDED, decision=decision, validity_json=json.dumps(validity, default=str))
    return _summary(rows, closed, complete, replay)


def _summary(rows, closed, complete, replay):
    # type: (List[Dict[str, Any]], set, List[int], List[int]) -> Dict[str, Any]
    """Which planned goals are done, which need the next rerun index, from decided goal rows."""
    done, rerun_next, decided = set(), {}, []
    for r in rows:
        if r["row_type"] != GOAL or r["state"] != DECIDED:
            continue
        if r["session_attempt_id"] and r["session_attempt_id"] not in closed:
            continue                     # inside an interrupted session: replayed, not counted
        decided.append(r)
        if r["decision"] in ("accept", "stop"):
            done.add(r["logical_goal_id"])
        elif r["decision"] == "rerun":
            rerun_next[r["logical_goal_id"]] = max(rerun_next.get(r["logical_goal_id"], 0), r["rerun_index"] + 1)
    for lid in done:
        rerun_next.pop(lid, None)
    return {"done": done, "rerun_next": rerun_next, "complete_sessions": complete,
            "replay_sessions": replay, "decided_rows": decided}


def repair_ledger(path, decided_rows, line_of):
    # type: (str, Iterable[Dict[str, Any]], Any) -> int
    """
    One ledger line per decided execution: drop a partial last line, append missing ones.

    Args:
        path: ledger JSONL file.
        decided_rows: rows from reconcile()['decided_rows'].
        line_of: row -> dict for the ledger line (must carry 'execution_key').

    Returns:
        number of lines appended.
    """
    have, good = set(), []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue                 # a line cut by a crash is dropped, then rebuilt from the store
                good.append(line if line.endswith("\n") else line + "\n")
                have.add(rec.get("execution_key"))
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(good)
    added = 0
    for r in decided_rows:
        if r["execution_key"] not in have:
            append_line(path, line_of(r))
            have.add(r["execution_key"])
            added += 1
    return added


def append_line(path, rec):
    # type: (str, Dict[str, Any]) -> None
    """Append one JSON line and push it to disk before returning."""
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, default=str, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
