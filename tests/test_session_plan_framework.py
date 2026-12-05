"""Session plans register plugin agent frameworks (BFCL bfcl_react) before a goal runs."""
import inspect

import pytest

from core.execution import session_plan as SP
from core.execution.frameworks.bootstrap import framework_registry


def test_builtin_task_changes_nothing():
    assert SP.check_framework({"id": "t", "framework": "builtin"}) is None
    assert SP.check_framework({"id": "t"}) is None


def test_bfcl_framework_registered_and_resolvable():
    assert SP.check_framework({"id": "bfcl_multi_turn_base_109", "framework": "bfcl_react"}) == "bfcl_react"
    assert "bfcl_react" in framework_registry.get_all()


def test_unknown_framework_stops_before_the_goal():
    with pytest.raises(ValueError, match="no_such_framework"):
        SP.check_framework({"id": "x", "framework": "no_such_framework"})


def test_unit_builder_checks_the_framework_first():
    src = inspect.getsource(SP._make_unit)
    assert src.index("check_framework(task_dict)") < src.index("AgenticExecutor(cfg)")
