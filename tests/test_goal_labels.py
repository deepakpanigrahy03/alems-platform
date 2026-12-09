"""goal_labels: category and level from task meta or the task itself."""
from core.execution.goal_execution_manager import goal_labels


def test_meta_wins():
    assert goal_labels({"category": "code", "meta": {"category": "factual", "level": 2}}) == ("factual", 2)


def test_top_level_used_when_meta_lacks_it():
    assert goal_labels({"category": "reasoning", "level": 3, "meta": {}}) == ("reasoning", 3)


def test_no_meta_key():
    assert goal_labels({"category": "tool_use"}) == ("tool_use", None)


def test_fallback_unchanged():
    assert goal_labels({"id": "x"}) == ("custom", None)


def test_level_zero_kept():
    assert goal_labels({"meta": {"category": "code", "level": 0}, "level": 5}) == ("code", 0)
