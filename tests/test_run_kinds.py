"""
Tests for run file kinds and run settings (core/execution/run_kinds.py); files written before
kinds keep working unchanged.
"""
import pytest

from core.execution.run_kinds import KindError, check_file, resolve_run_settings


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


PROFILE = "tasks: [{id: t1}]\nproviders: [{name: p1}]\n"
PLAN = "session_plan: {plugin: fixed_pause, params: {}}\ntasks: [{id: t1}]\n"
SCHED = "schedule: {tasks: {}}\nstudy: {name: s}\n"


def test_each_kind_accepted(tmp_path):
    assert check_file(_write(tmp_path, "a.profile.yaml", "kind: profile\nkind_version: 1\n" + PROFILE)) == "profile"
    assert check_file(_write(tmp_path, "b.plan.yaml", "kind: plan\nkind_version: 1\n" + PLAN)) == "plan"
    assert check_file(_write(tmp_path, "c.schedule.yaml", "kind: schedule\nkind_version: 1\n" + SCHED)) == "schedule"


@pytest.mark.parametrize("name,text,needle", [
    ("a.profile.yaml", PROFILE, "no kind key"),
    ("a.profile.yaml", "kind: job\nkind_version: 1\n" + PROFILE, "unknown kind"),
    ("a.yaml", "kind: profile\nkind_version: 1\n" + PROFILE, "file name says no kind"),
    ("a.plan.yaml", "kind: profile\nkind_version: 1\n" + PROFILE, "file name says plan"),
    ("a.plan.yaml", "kind: plan\nkind_version: 1\n" + PROFILE, "needs a session_plan block"),
    ("a.profile.yaml", "kind: profile\nkind_version: 1\n" + PLAN, "must not carry a session_plan"),
    ("a.profile.yaml", "kind: profile\nkind_version: 2\n" + PROFILE, "kind_version"),
])
def test_refusals_name_file_and_kind(tmp_path, name, text, needle):
    p = _write(tmp_path, name, text)
    with pytest.raises(KindError) as e:
        check_file(p)
    assert needle in str(e.value) and str(p) in str(e.value)


def test_settings_precedence():
    s = resolve_run_settings({}, "schedule", sandbox={})
    assert (s["recording"], s["gate"], s["session_goals"]) == ("off", "idle", 50)
    s = resolve_run_settings({}, "profile", sandbox={"recording": "continuous", "gate": "thermal"})
    assert (s["recording"], s["gate"]) == ("continuous", "thermal") and s["source"]["gate"] == "sandbox"
    s = resolve_run_settings({"run": {"gate": "idle", "session_goals": 20}}, "profile",
                             sandbox={"gate": "thermal"})
    assert (s["gate"], s["session_goals"], s["source"]["gate"]) == ("idle", 20, "file")


def test_legacy_recording_key_honoured():
    s = resolve_run_settings({"recording": {"enabled": True}}, None, sandbox={"recording": "off"})
    assert s["recording"] == "continuous" and s["source"]["recording"] == "legacy"
    s = resolve_run_settings({"recording": {"enabled": False}}, None, sandbox={"recording": "continuous"})
    assert s["recording"] == "off"


@pytest.mark.parametrize("run", [{"recording": "on"}, {"gate": "cool"}, {"session_goals": 0},
                                 {"session_goals": True}])
def test_bad_settings_refused(run):
    with pytest.raises(KindError):
        resolve_run_settings({"run": run}, "profile", sandbox={})


def test_files_written_before_kinds_are_not_declared(tmp_path):
    assert check_file(_write(tmp_path, "old.yaml", PROFILE)) is None
    assert check_file(_write(tmp_path, "old_plan.yaml", PLAN)) is None
    assert check_file(_write(tmp_path, "old_sched.yaml", SCHED)) is None
