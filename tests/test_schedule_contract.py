"""
Schedule builder contract (alems_sdk.schedule) and the recovery builder's registration.
"""
import pytest

from alems_sdk import schedule as contract


class _Toy(contract.ScheduleBuilderABC):
    NAME = "toy"
    DEFAULTS = {"experiment_type": "normal", "workflow_mode": "linear", "quality_enabled": False,
                "max_retries": 0, "country": "XX", "prepare": "p", "classifier": "c"}

    def build_queue(self, sched, families=None):
        return [{"id": "i%d" % n, "kind": "block", "position": n, "goals": []} for n in range(sched["n"])]

    def count_goals(self, queue):
        return {"goals": 0}

    def parse_option(self, opt):
        p, _, a = opt.partition("@")
        return p, a or self.ARM_FIXED


def test_toy_builder_fits_the_contract():
    assert contract.check_builder(_Toy) == []
    assert contract.conformance_problems(_Toy(), {"n": 3}) == []


def test_contract_problems_reported():
    class Old(_Toy):
        CONTRACT_VERSION = 0
        NAME = ""
        DEFAULTS = {"colour": "red"}
    problems = " ".join(contract.check_builder(Old))
    assert "contract version" in problems and "NAME is empty" in problems and "colour" in problems
    assert contract.check_builder(dict) != []


def test_profile_overrides_defaults_and_missing_values_refused():
    r = contract.resolve_run_values(_Toy(), {"max_retries": 2, "name": "s"})
    assert r["max_retries"] == 2 and r["country"] == "XX"

    class Partial(_Toy):
        DEFAULTS = {"country": "XX"}
    with pytest.raises(ValueError):
        contract.resolve_run_values(Partial(), {})


def test_recovery_builder_registered():
    from importlib.metadata import entry_points
    eps = entry_points()
    group = eps.select(group=contract.GROUP) if hasattr(eps, "select") else eps.get(contract.GROUP, [])
    rec = [ep for ep in group if ep.name == "recovery"]
    assert rec, "recovery builder not registered (pip install -e alems-plugin-bfcl --no-deps)"
    cls = rec[0].load()
    assert contract.check_builder(cls) == []
    assert cls.DEFAULTS["prepare"] == "bfcl"


def test_study_wide_attempts_fills_families_without_their_own(monkeypatch):
    from alems_plugin_bfcl import recovery_schedule as rs
    seen = {}
    monkeypatch.setattr(rs, "build_queue", lambda sched, families=None: seen.setdefault("s", sched) and [])
    sched = {"attempts": 4, "families": {"a": {"options": []}, "b": {"options": [], "attempts": 6}}}
    rs.RecoverySchedule().build_queue(sched)
    assert seen["s"]["families"]["a"]["attempts"] == 4 and seen["s"]["families"]["b"]["attempts"] == 6
    assert "attempts" not in sched["families"]["a"]          # the profile's own dict is not changed
    seen.clear()
    rs.RecoverySchedule().build_queue({"families": {"a": {}}})
    assert "attempts" not in seen["s"]["families"]["a"]      # without schedule.attempts nothing changes
