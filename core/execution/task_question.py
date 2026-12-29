"""The question of a goal, resolved where linear and agentic goals both pass (46.28).

Author: Deepak Panigrahy

A tier 1 task (a benchmark block and no static prompt) takes its question from BenchmarkLoader.
Only run_experiment.py did this before (experiment_runner.resolve_task_prompt), so goals run by
sequences and campaigns reached the model as "Task: None". Same rule as resolve_task_prompt;
a tier 1 task whose question cannot be loaded is refused before anything is measured.
"""
import logging

logger = logging.getLogger(__name__)


def tier_of(task):
    return task.get("tier", 1 if task.get("benchmark") and not task.get("prompt") else 3)


def ensure_question(task):
    """The task with its question; a copy when it had to be loaded. ValueError when it cannot be."""
    if tier_of(task) != 1 or task.get("prompt"):
        if not task.get("prompt"):
            logger.warning("task %s has no prompt (tier %s)", task.get("id"), tier_of(task))
        return task
    b = task.get("benchmark") or {}
    try:
        from core.execution.benchmark_loader import BenchmarkLoader
        s = BenchmarkLoader().get_task_prompt(dataset=b["dataset"], sample_id=b["sample_id"])
    except Exception as exc:
        raise ValueError("task %s: benchmark prompt not loaded (%s)" % (task.get("id"), exc)) from exc
    if not s.get("prompt"):
        raise ValueError("task %s: benchmark returned an empty question" % task.get("id"))
    out = dict(task)
    out["prompt"] = s["prompt"]
    out["expected_answer"] = s.get("expected_answer")
    out["difficulty"] = s.get("difficulty", "medium")
    return out


def goal_inputs(task):
    """(task, prompt) for the harness: the question loaded first, then the prompt taken from it (46.28c).

    The goal path sends this prompt to run_linear and run_agentic; the no GPU check calls this same
    function, so what it prints is what a goal sends.
    """
    task = ensure_question(task)
    return task, task.get("prompt", "")
