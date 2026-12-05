"""In a session mixing goal kinds, the prepare hook goes only to goals with a plugin agent framework."""
import inspect

from core.execution import session_plan as SP


def test_unit_builder_scopes_prepare_to_plugin_frameworks():
    src = inspect.getsource(SP._make_unit)
    assert "framework = check_framework(task_dict)" in src
    assert 'getattr(rt.args, "session_plan", None) if framework else None' in src
    assert src.index("framework = check_framework(task_dict)") < src.index("attach_prepare(")


def test_builtin_task_has_no_framework_so_no_prepare():
    assert SP.check_framework({"id": "tg_single_calc"}) is None


def test_bfcl_task_has_a_framework_so_gets_prepare():
    assert SP.check_framework({"id": "bfcl_multi_turn_base_1", "framework": "bfcl_react"}) == "bfcl_react"
