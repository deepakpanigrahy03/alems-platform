"""46.32 goal records. Author: Deepak Panigrahy. Run: python3 tests/test_goal_records_46_32.py"""
import os, sqlite3, sys
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from core.recording import hook          # noqa: E402
from core.campaign.store import CampaignStore   # noqa: E402


class _Rec(object):
    """The recorder's pause and resume rules: a second pause is ignored, as in thermal_exposure."""
    def __init__(self):
        self._paused, self.slots, self.open = False, [], None

    def pause(self):
        if self._paused:
            return
        self._paused, self.open = True, len(self.slots) + 1

    def resume(self):
        if not self._paused:
            return
        self._paused = False
        self.slots.append(self.open)


class _W(object):
    def __init__(self, con):
        self.con = con

    def execute(self, sql, params=()):
        self.con.execute(sql, params)
        self.con.commit()


def main():
    # B. crash between start and end: the next run still gets its own slot
    r = _Rec()
    hook.set_active(r)
    hook.notify_run_start()               # run 1 starts, then its goal raises: no notify_run_end
    hook.notify_run_start()               # run 2 starts
    hook.notify_run_end()
    assert r.slots == [1, 2], r.slots     # before 46.32: [1], both runs in one slot
    hook.notify_run_end()                 # an extra end (the crash path) is harmless
    assert r.slots == [1, 2]
    hook.clear_active(r)
    # A. the crash path calls notify_run_end and stores the traceback
    src = open(os.path.join(HERE, "core", "execution", "goal_execution_manager.py")).read()
    i = src.index("# 46.32: a goal that raised mid run")
    assert "except BaseException" in src[max(0, i - 400):i]
    blk = src[i:i + 2500]
    assert "_rec_hook.notify_run_end()" in blk and "error_message" in blk
    # C. heat stop closes running attempts only
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, status TEXT, abort_reason TEXT, "
                "finished_at TEXT, updated_at TEXT)")
    con.execute("INSERT INTO goal_attempt VALUES (1, 'running', NULL, NULL, NULL)")
    con.execute("INSERT INTO goal_attempt VALUES (2, 'success', NULL, '2026-12-23 18:00:00', NULL)")
    CampaignStore(_W(con)).close_running_attempts("heat_stop")
    rows = con.execute("SELECT attempt_id, status, abort_reason, finished_at IS NOT NULL FROM goal_attempt "
                       "ORDER BY attempt_id").fetchall()
    assert rows == [(1, "cancelled", "heat_stop", 1), (2, "success", None, 1)], rows
    try:
        CampaignStore(_W(con)).close_running_attempts("hot")
        raise AssertionError("bad reason accepted")
    except ValueError:
        pass
    rsrc = open(os.path.join(HERE, "core", "campaign", "runner.py")).read()
    assert 'self.store.close_running_attempts("heat_stop")' in rsrc
    print("test_goal_records_46_32: ok")


if __name__ == "__main__":
    main()
