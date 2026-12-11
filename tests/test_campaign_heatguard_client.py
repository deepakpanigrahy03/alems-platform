"""Spec 46.12 part 1: HeatguardClient wraps plans and maps heatguard exit codes."""
import core.campaign.watchdog_client as wc


class FakeProc(object):
    """Stands in for heatguard: running until finish(code)."""

    def __init__(self, cmd, **kw):
        self.cmd, self.kw, self.code, self.pid = cmd, kw, None, 99999
        FakeProc.last = self

    def poll(self):
        return self.code


def _client(tmp_path, **kw):
    c = wc.HeatguardClient(popen=FakeProc, **kw)
    c.log_dir = str(tmp_path)
    return c


def _start(c):
    return c.send("supervise", "c1", "run", 7, {"command": ["alems", "sequence", "p.yaml"], "env": {"T": "1"}})


def test_wrap_passes_no_temperature_levels(tmp_path):
    c = _client(tmp_path)
    assert _start(c).outcome == "accepted"
    cmd = FakeProc.last.cmd
    assert cmd[:2] == ["heatguard", "run"] and cmd[-3:] == ["alems", "sequence", "p.yaml"]
    assert not any("stop_c" in x or "stop_hits" in x or "ceiling" in x for x in cmd)
    assert FakeProc.last.kw["env"]["T"] == "1" and FakeProc.last.kw["start_new_session"]
    assert c.status()["workload"] == wc.WORKLOAD_RUNNING


def test_exit_code_mapping(tmp_path):
    expect = {0: wc.WORKLOAD_EXITED, 77: wc.WORKLOAD_STOPPED_THERMAL, 2: wc.WORKLOAD_EXITED,
              78: wc.WORKLOAD_PAUSED, 79: wc.WORKLOAD_PAUSED, 80: wc.WORKLOAD_PAUSED,
              81: wc.WORKLOAD_PAUSED, 4: wc.WORKLOAD_PAUSED}
    for code, state in expect.items():
        c = _client(tmp_path)
        _start(c)
        FakeProc.last.code = code
        st = c.status()
        assert st["workload"] == state, code
        assert st["exit_code"] == code


def test_log_appended_with_header_per_restart(tmp_path):
    c = _client(tmp_path)
    _start(c)
    FakeProc.last.code = 77
    c.status()
    _start(c)
    text = (tmp_path / "workload_output.log").read_text()
    assert "=== start 1" in text and "=== start 2" in text
    assert "previous stop: heat stop (77)" in text


def test_second_start_refused_while_running(tmp_path):
    c = _client(tmp_path)
    _start(c)
    assert c.send("supervise", "c2", "run", 7, {"command": ["x"]}).outcome == "refused"


def test_guard_off_runs_bare(tmp_path):
    c = _client(tmp_path, guard_off=True)
    _start(c)
    assert FakeProc.last.cmd == ["alems", "sequence", "p.yaml"] and c.available()


def test_overrides_become_sets(tmp_path):
    c = _client(tmp_path)
    c.overrides = {"stop_c": 60}
    _start(c)
    assert "stop_c=60" in FakeProc.last.cmd and FakeProc.last.cmd.index("--") > FakeProc.last.cmd.index("stop_c=60")


def test_restarted_runner_attaches_not_restarts(tmp_path, monkeypatch):
    """A child that outlived its runner is supervised, never started twice."""
    c = _client(tmp_path)
    monkeypatch.setattr(wc.HeatguardClient, "_orphan_alive", lambda self: True)
    monkeypatch.setattr(wc.HeatguardClient, "_orphan_pid", lambda self: 4242)
    FakeProc.last = None
    ack = _start(c)
    assert ack.outcome == "accepted" and "attached" in ack.detail and FakeProc.last is None
    assert c.status()["workload"] == wc.WORKLOAD_RUNNING
