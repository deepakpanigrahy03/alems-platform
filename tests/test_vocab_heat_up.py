"""thermal_session accepts heat_up spans and the goal_slot arm (46.15)."""
import pytest
from alems_sdk.spans import SpanContractError
from extensions.thermal_exposure.vocabulary import THERMAL_SESSION as V


def test_heat_up_opens_in_workload_and_session():
    V.validate_open("heat_up", "workload")
    V.validate_open("heat_up", "session")


def test_heat_up_closes_with_plan_attrs():
    V.validate_close("heat_up", {"target_c": 65.0, "start_c": 48.2, "end_c": 65.1,
                                 "reached": True, "max_s": 600.0, "actual_s": 41.0,
                                 "reason": "reached"})


def test_heat_up_minimal_attrs():
    V.validate_close("heat_up", {"target_c": 65.0, "reached": False,
                                 "max_s": 600.0, "actual_s": 600.0})


def test_goal_slot_arm():
    base = {"goal_id": "g", "workflow": "agentic", "attempt_run_ids": [1], "success": True}
    V.validate_close("goal_slot", dict(base, arm="warm"))
    V.validate_close("goal_slot", base)
    with pytest.raises(SpanContractError):
        V.validate_close("goal_slot", dict(base, arm="hot"))
