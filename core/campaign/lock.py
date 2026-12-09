"""
One OS-level advisory lock per machine, shared by `alems campaign run` and `alems sequence`.

flock() on a machine-wide lock file (Linux and macOS). The kernel drops the lock when the
holder dies, so a stale lock never blocks; the file still records who held it (pid and
process start time) so a dead holder is reported and the new holder reconciles first.
No process-name matching anywhere.

A campaign runner holds the lock for the whole campaign and starts `alems sequence` as a
child. The child is allowed through because it carries the holder's token in the
environment (ALEMS_MACHINE_LOCK_TOKEN) and the holder is alive.
"""
import fcntl
import json
import os
import subprocess
import sys
import uuid
from typing import Any, Dict, Optional

LOCK_ENV = "ALEMS_MACHINE_LOCK"              # optional override of the lock file path
TOKEN_ENV = "ALEMS_MACHINE_LOCK_TOKEN"       # set by the holder for its own children
DEFAULT_LOCK = os.path.join("~", ".alems", "locks", "machine.lock")

_HELD = {}  # type: Dict[str, Any]   # keeps the lock fd open for the process lifetime (sequence path)


def lock_path():
    # type: () -> str
    """The machine lock file path."""
    return os.path.expanduser(os.environ.get(LOCK_ENV) or DEFAULT_LOCK)


def process_start_time(pid):
    # type: (int) -> Optional[str]
    """Start time of a process as text (Linux: /proc stat field 22; macOS: ps lstart), or None if gone."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/%d/stat" % pid) as f:
                return f.read().rsplit(")", 1)[1].split()[19]
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except Exception:
        return None


class LockHeld(RuntimeError):
    """Another live process holds the machine lock."""

    def __init__(self, holder):
        # type: (Dict[str, Any]) -> None
        self.holder = holder
        super(LockHeld, self).__init__("machine lock held by pid %s (%s)" % (holder.get("pid"), holder.get("command")))


class MachineLock(object):
    """The lock file and its holder record."""

    def __init__(self, path=None):
        # type: (Optional[str]) -> None
        self.path = path or lock_path()
        self.fd = None  # type: Optional[int]
        self.token = None  # type: Optional[str]
        self.previous = None  # type: Optional[Dict[str, Any]]

    def read_holder(self):
        # type: () -> Optional[Dict[str, Any]]
        """The last holder written to the file, or None."""
        try:
            with open(self.path) as f:
                return json.loads(f.read() or "null")
        except (OSError, ValueError):
            return None

    def acquire(self, command):
        # type: (str) -> Dict[str, Any]
        """
        Take the lock atomically or raise LockHeld.

        Returns:
            The holder record written. self.previous holds a dead previous holder, if any.
        """
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise LockHeld(self.read_holder() or {})
        self.previous = self.read_holder()   # whatever is in the file now belongs to a dead holder
        self.fd, self.token = fd, uuid.uuid4().hex
        holder = {"pid": os.getpid(), "start_time": process_start_time(os.getpid()), "token": self.token,
                  "command": command}
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, json.dumps(holder).encode())
        os.fsync(fd)
        return holder

    def refresh_holder(self):
        # type: () -> None
        """Rewrite the holder record with the current pid (after detaching, the pid changes)."""
        if self.fd is None:
            return
        holder = {"pid": os.getpid(), "start_time": process_start_time(os.getpid()), "token": self.token,
                  "command": (self.read_holder() or {}).get("command")}
        os.ftruncate(self.fd, 0)
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.write(self.fd, json.dumps(holder).encode())
        os.fsync(self.fd)

    def release(self):
        # type: () -> None
        """Release the lock (the holder record stays, for diagnostics)."""
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None

    def child_env(self):
        # type: () -> Dict[str, str]
        """Environment for children allowed to run under this lock."""
        return {TOKEN_ENV: self.token or ""}


def holder_is_alive(holder):
    # type: (Optional[Dict[str, Any]]) -> bool
    """True when the recorded pid exists and has the recorded start time (pid reuse is not enough)."""
    if not holder or not holder.get("pid"):
        return False
    return process_start_time(int(holder["pid"])) == holder.get("start_time")


def hold_for_sequence(dry_run=False, path=None):
    # type: (bool, Optional[str]) -> Optional[str]
    """
    Called by `alems sequence`: hold the machine lock until the process exits.

    Returns:
        None when the sequence may run; otherwise a one-line message saying why not.
    """
    if dry_run:
        return None
    lock = MachineLock(path)
    holder = lock.read_holder()
    token = os.environ.get(TOKEN_ENV)
    if token and holder and holder.get("token") == token and holder_is_alive(holder):
        return None   # child of the campaign runner that holds the lock
    try:
        lock.acquire("alems sequence")
    except LockHeld as e:
        return ("another A-LEMS experiment holds the machine lock (pid %s: %s); one experiment per machine"
                % (e.holder.get("pid"), e.holder.get("command")))
    _HELD["sequence"] = lock
    return None
