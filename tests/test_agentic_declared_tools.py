"""
Each of the seven tool_sequence tasks must offer its declared tools to the agent,
and a task whose declared tools are all withheld must fail loudly.
"""
import pathlib

import pytest
import yaml

from core.execution.agentic import AgenticExecutor, ToolsNotOfferedError

TASKS_FILE = pathlib.Path(__file__).resolve().parents[1] / "config" / "tasks.yaml"


def _bare_executor(config_tools):
    """Executor without __init__: no provider or model is needed to test tool offering."""
    executor = AgenticExecutor.__new__(AgenticExecutor)
    executor.config = {"tools": config_tools}
    executor.supported_tools = list(config_tools)
    return executor

# Expected tools per task, as declared in tasks.yaml on 2026-12-06.
EXPECTED_TOOLS = {
    "db_query_analysis":      {"database_query"},
    "file_analysis_pipeline": {"file_processor"},
    "multi_source_research":  {"database_query", "api_query", "file_processor"},
    "debug_with_file_check":  {"file_processor"},
    "tool_chain_execution":   {"database_query", "file_processor"},
    "current_info_retrieval": {"api_query"},
    "multi_query_synthesis":  {"api_query"},
}


def _load_tasks():
    """Return tasks.yaml entries keyed by id."""
    data = yaml.safe_load(TASKS_FILE.read_text())
    tasks = data.get("tasks", data) if isinstance(data, dict) else data
    return {t["id"]: t for t in tasks if isinstance(t, dict) and "id" in t}


def _registered_tool_names():
    """Names of every tool the registry can execute."""
    from core.execution.tools.bootstrap import tool_registry, register_all_tool_providers
    register_all_tool_providers()
    return {t.name for p in tool_registry.get_all().values() for t in p().get_tools()}


@pytest.mark.parametrize("task_id", sorted(EXPECTED_TOOLS))
def test_task_offers_its_declared_tools(task_id):
    """The agent's tool list holds every declared tool, and the loud check passes."""
    task = _load_tasks()[task_id]
    declared = task.get("tool_sequence")
    assert set(declared) == EXPECTED_TOOLS[task_id]
    executor = _bare_executor([])
    executor._offer_declared_tools(declared)
    assert EXPECTED_TOOLS[task_id] <= set(executor.supported_tools)
    executor._require_declared_tools_offered()


@pytest.mark.parametrize("task_id", sorted(EXPECTED_TOOLS))
def test_declared_tools_exist_in_registry(task_id):
    """A declared tool that the registry cannot run would still fail at run time."""
    assert EXPECTED_TOOLS[task_id] <= _registered_tool_names()


def test_no_tools_offered_fails_loudly():
    """Declared tools all withheld (for example by a selector) raises, never runs silently."""
    executor = _bare_executor([])
    executor._offer_declared_tools(["api_query"])
    executor.supported_tools = []
    with pytest.raises(ToolsNotOfferedError):
        executor._require_declared_tools_offered()


def test_config_tool_list_is_not_mutated():
    """Offering tools for one run must not change the shared config list."""
    config_tools = ["calculator"]
    executor = _bare_executor(config_tools)
    executor._offer_declared_tools(["database_query"])
    assert config_tools == ["calculator"]
