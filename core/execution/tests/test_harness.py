#!/usr/bin/env python3
"""
================================================================================
TEST HARNESS – Quick verification that harness works
================================================================================
"""

import os
import sys
import time
from pathlib import Path
# Ensure project root is in path when run as script
_project_root = Path(__file__).parent.parent.parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))
from core.utils.preflight import preflight

import requests  # Add this for IP geolocation
from dotenv import load_dotenv

load_dotenv()  # Looks for .env in the current directory or parent directories
from core.execution.experiment_runner import ExperimentRunner

# ============================================================================
# Add project root to Python path
# ============================================================================
project_root = Path(__file__).parent.parent.parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import argparse
import socket
from datetime import datetime

import psutil

from core.config_loader import ConfigLoader
from core.database.manager import DatabaseManager
from core.execution.agentic import AgenticExecutor
from core.execution.harness import ExperimentHarness
from core.execution.linear import LinearExecutor
from core.execution.optimizer_wrapper import OptimizedExecutorWrapper
import logging
logger = logging.getLogger(__name__)
progress = logging.getLogger("alems.progress")  # 39.5.2e run progress
from core.observability.console import get_console
from core.utils.task_loader import get_task_by_id, load_tasks
from core.execution.experiment_config_loader import apply_config
from core.execution.goal_execution_manager import execute_goal
from core.execution.goal_tracker import GoalTracker
from core.execution.retry_coordinator import RetryCoordinator
 
_goal_tracker = GoalTracker()       # stateless singleton
_retry_coordinator = RetryCoordinator()


def get_country_from_ip():
    """
    Attempt to derive the country code from the current public IP address.
    Uses ipapi.co (free, no API key required for basic lookups).
    Returns a two‑letter country code, or None if it fails.
    """
    try:
        response = requests.get("https://ipapi.co/json/", timeout=5)
        if response.status_code == 200:
            data = response.json()
            country_code = data.get("country_code")
            if country_code and len(country_code) == 2:
                return country_code.upper()
        logger.warning("ip geolocation returned status %s", response.status_code)
    except Exception as e:
        logger.warning("ip geolocation failed: %s", e)
    return None


def parse_arguments():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description="Test experiment harness")
    parser.add_argument(
        "--repetitions",
        "-n",
        type=int,
        default=3,
        help="Number of repetitions (default: 3)",
    )
    parser.add_argument(
        "--cool-down", type=int, default=None, help="Seconds between runs"
    )
    parser.add_argument(
        "--task",
        "-t",
        type=str,
        default=None,
        help="Custom task prompt (overrides --task-id if provided)",
    )
    parser.add_argument(
        "--task-id",
        type=str,
        default="gsm8k_basic",
        help="Task ID from config/tasks.yaml (default: gsm8k_basic, ignored if --task is used)",
    )
    parser.add_argument(
        "--list-tasks", action="store_true", help="List all available tasks and exit"
    )
    parser.add_argument("--no-warmup", action="store_true", help="Skip warmup runs")
    parser.add_argument(
        "--provider",
        type=str,
        default="groq",
        help="Provider from models.yaml e.g. groq, llama_cpp, ollama_remote (default: groq)",
    )
    parser.add_argument("--model", type=str, default=None,
        help="Model ID. If omitted uses first model for provider.")
    
    parser.add_argument("--mode", choices=["linear","agentic","both"], default="both",
        help="linear | agentic | both (default: both)")    
    parser.add_argument(
        "--country",
        type=str,
        default=None,
        help="Country code for sustainability (e.g., US, IN, FR). "
        "If not provided, derives from IP and falls back to US.",
    )
    parser.add_argument(
        "--ip-detect",
        action="store_true",
        help="Force IP‑based country detection (overrides --country if both given)",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug")
    parser.add_argument(
        "--save-db", action="store_true", help="Save results to database"
    )
    parser.add_argument(
        "--optimizer", action="store_true", help="Use optimizer wrapper"
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Show detailed hardware output per pair"
    )
    parser.add_argument(
        '--experiment-type',
        default='normal',
        choices=[
            'normal','overhead_study','retry_study','failure_injection',
            'quality_sweep','calibration','ablation','pilot','debug',
        ],
        help='Research intent of this experiment run.',
    )
    parser.add_argument(
        '--experiment-goal',
        default=None,
        help='Human readable research question being answered.',
    )
    parser.add_argument(
        '--workflow-mode',
        default='comparison',
        choices=['linear', 'agentic', 'comparison'],
        help='Which workflow sides to run. comparison runs both.',
    )
    parser.add_argument(
        '--config',
        default=None,
        help='Path to experiment config YAML. Overrides individual CLI args.',
    )
    
    return parser.parse_args()


def _list_tasks_and_exit() -> int:
    """Print available tasks and return exit code."""
    tasks = load_tasks()
    con = get_console()
    con.section("available tasks")
    for t in tasks:
        con.line(f"{t['id']:<15} | level {t['level']} | {t['tool_calls']} tools | {t['name']}", indent=1)
    return 0
 
 
def _setup_experiment(args):
    """
    Load config, resolve task, build harness and runner.
 
    Returns dict with all objects main() needs to run the experiment.
    Raises SystemExit on unrecoverable setup failure.
    """
    # Country resolution — single place, no inline logic in main()
    country_code = "US"
    if args.ip_detect or (args.country is None and args.ip_detect):
        progress.info("country  detecting from public ip")
        detected = get_country_from_ip()
        if detected:
            country_code = detected
            progress.info("country  %s (detected)", country_code)
        else:
            logger.warning("country detection failed; default %s used", country_code)
    elif args.country:
        country_code = args.country.upper()
        progress.info("country  %s (provided)", country_code)
    else:
        progress.info("country  %s (default)", country_code)
 
    # Config and hardware
    progress.info("loading configuration")
    config = ConfigLoader()
    settings = config.get_settings()
    hw_config = config.get_hardware_config()
    settings_dict = settings.__dict__ if hasattr(settings, "__dict__") else settings
    engine_config = hw_config.copy()
    engine_config["settings"] = settings_dict
 
    # Repetitions and cool-down — config wins over defaults, args win over config
    if hasattr(settings, "experiment"):
        default_repetitions = getattr(settings.experiment, "default_iterations", 10)
        default_cool_down   = getattr(settings.experiment, "cool_down_seconds", 30)
    elif isinstance(settings, dict):
        exp_settings        = settings.get("experiment", {})
        default_repetitions = exp_settings.get("default_iterations", 10)
        default_cool_down   = exp_settings.get("cool_down_seconds", 30)
    else:
        default_repetitions = 10
        default_cool_down   = 30
 
    repetitions = args.repetitions if args.repetitions is not None else default_repetitions
    cool_down   = args.cool_down   if args.cool_down   is not None else default_cool_down
 
    # Task resolution
    if args.task:
        task_prompt = args.task
        task_id     = "custom"
        task_name   = "Custom Task"
        task        = {"id": task_id, "name": task_name, "meta": {}}
        progress.info("task  custom (%d chars)", len(task_prompt))
    else:
        task = get_task_by_id(args.task_id)
        if not task:
            logger.error("task id %s not found; use --list-tasks", args.task_id)
            sys.exit(1)
        task_prompt = task["prompt"]
        task_id     = task["id"]
        task_name   = task["name"]
        progress.info("task  %s (level %s, %d chars)", task_name, task["level"], len(task_prompt))
 
    # Model configs
    logger.info("loading %s model configs", args.provider)
    models_for_provider = config.list_models(args.provider)
    if not models_for_provider:
        logger.error("no models found for provider %s", args.provider)
        sys.exit(1)
    model_id       = args.model if args.model else models_for_provider[0]["model_id"]
    linear_config  = config.get_model_config_v2(args.provider, model_id)
    agentic_config = config.get_model_config_v2(args.provider, model_id)
 
    dummy = type("obj", (object,), {"config": linear_config})()
    preflight(dummy, args.provider)
 
    if not linear_config or not agentic_config:
        logger.error("failed to load %s model configurations", args.provider)
        sys.exit(1)
 
    progress.info("model  linear %s  agentic %s", linear_config.get("name"), agentic_config.get("name"))
 
    # Executors
    logger.info("creating executors")
    if args.optimizer:
        from core.execution.optimizer_wrapper import OptimizedExecutorWrapper
        agentic = OptimizedExecutorWrapper(agentic_config, "agentic")
        linear  = OptimizedExecutorWrapper(linear_config,  "linear")
    else:
        agentic = AgenticExecutor(agentic_config)
        linear  = LinearExecutor(linear_config)
    progress.info("optimizer  %s", "yes" if args.optimizer else "no")
 
    # Harness and runner
    logger.info("creating harness")
    harness          = ExperimentHarness(config)
    from core.observability import run_report as _run_report
    _run_report.header(
        harness=harness, config=config, providers=[args.provider],
        tasks=[{"name": task_id, "level": "see task line"}],
        repetitions=getattr(args, "repetitions", None), country=country_code,
        model=getattr(args, "model", None),
    )
    runner           = ExperimentRunner(config, args)
    # Safety guard: opened before any experiment row (raises GuardRefused when refused).
    from core.safety import hook as _safety_hook
    _safety_hook.ensure_guard("test_harness")

    # B3: build serving engine adapter and cache collector from YAML config.
    import core.serving.bootstrap  # noqa: F401
    import core.telemetry.engine_backed_collector  # noqa: F401
    from core.serving.registry import ServingEngineRegistry
    from core.telemetry.engine_backed_collector import EngineBackedCollector
    _serving_cfg = getattr(args, "serving_engine", None)
    args.cache_collector = EngineBackedCollector(
        ServingEngineRegistry.from_config(_serving_cfg)
    )

    baseline         = runner.ensure_baseline(harness)
    harness.baseline = baseline
 
    return {
        "config":         config,
        "harness":        harness,
        "runner":         runner,
        "linear":         linear,
        "agentic":        agentic,
        "linear_config":  linear_config,
        "agentic_config": agentic_config,
        "task":           task,
        "task_prompt":    task_prompt,
        "task_id":        task_id,
        "task_name":      task_name,
        "country_code":   country_code,
        "repetitions":    repetitions,
        "cool_down":      cool_down,
    }
 
 
def _run_experiment(setup: dict, args) -> tuple:
    """
    Run all repetitions. Handles DB setup, rep loop, and DB teardown.
 
    Respects workflow_mode — runs only the requested sides.
    Returns (all_linear, all_agentic, all_taxes).
    """
    harness        = setup["harness"]
    runner         = setup["runner"]
    linear         = setup["linear"]
    agentic        = setup["agentic"]
    linear_config  = setup["linear_config"]
    agentic_config = setup["agentic_config"]
    task           = setup["task"]
    task_prompt    = setup["task_prompt"]
    task_id        = setup["task_id"]
    task_name      = setup["task_name"]
    country_code   = setup["country_code"]
    repetitions    = setup["repetitions"]
    cool_down      = setup["cool_down"]
    config         = setup["config"]
 
    workflow_mode = getattr(args, "workflow_mode", "comparison")
 
    # DB setup — only when saving
    db = exp_id = hw_id = None
    if args.save_db:
        db, hw_id, env_id = runner.setup_database()
        config.sync_task_categories(db.db.conn)
        exp_id = runner.create_experiment(
            db, task_id, task_name, args.provider, linear_config,
            country_code, args.repetitions, hw_id, env_id,
            optimizer=args.optimizer,
            experiment_type=getattr(args, "experiment_type", "normal"),
            experiment_goal=getattr(args, "experiment_goal", None),
            declared_dedicated_machine=getattr(args, "declared_dedicated_machine", None),
            workflow_mode=workflow_mode,
        )
 
    all_linear     = []
    all_agentic    = []
    all_taxes      = []
    runs_completed = 0
 
    try:
        for rep in range(repetitions):
            progress.info("repetition %d/%d", rep + 1, repetitions)
            from core.observability import status as _obs_status
            _obs_status.set_context(rep=rep + 1, total=repetitions)
 
            linear_result  = None
            agentic_result = None
 
            # Normal path only — retry path skips harness here.
            # When max_retries > 0, execute_goal() owns the full lifecycle:
            # harness execution + persistence + goal/attempt state transitions.
            # Running harness here AND in execute_goal() would double-execute
            # and corrupt energy accounting and attempt numbering.
            max_retries = getattr(args, "max_retries", 0)
            if max_retries == 0:
                # Run linear side if requested
                if workflow_mode in ("linear", "comparison"):
                    linear_result = harness.run_linear(
                        executor=linear,
                        prompt=task_prompt,
                        task_id=task_id,
                        is_cloud=not linear_config.get("is_local", False),
                        country_code=country_code,
                        run_number=rep + 1,
                    )
                    all_linear.append(linear_result)
 
                # Run agentic side if requested
                if workflow_mode in ("agentic", "comparison"):
                    agentic_result = harness.run_agentic(
                        executor=agentic,
                        task=task_prompt,
                        task_id=task_id,
                        is_cloud=not agentic_config.get("is_local", False),
                        country_code=country_code,
                        run_number=rep + 1,
                        tool_graph=task.get("tool_graph"),
                        declared_tools=task.get("tool_sequence"),
                        # Same framework routing as execute_goal.
                        framework_type=task.get("framework", "builtin"),
                    )
                    all_agentic.append(agentic_result)
 
            # Tax only meaningful when both sides ran
            if linear_result and agentic_result:
                linear_energy  = linear_result["ml_features"]["energy_j"]
                agentic_energy = agentic_result["ml_features"]["energy_j"]
                # B19: unknown energy gives an unknown tax (None), never 0
                tax = (agentic_energy / linear_energy) if (agentic_energy is not None and linear_energy is not None
                                                           and linear_energy > 0) else None
                if tax is not None:
                    all_taxes.append(tax)
                progress.info("pair %d  linear %s J  agentic %s J  tax %sx", rep + 1,
                              *[("%.4f" % _v) if _v is not None else "unknown" for _v in (linear_energy, agentic_energy, tax)])
            elif linear_result:
                energy = linear_result["ml_features"]["energy_j"]
                progress.info("repetition %d  linear %s J", rep + 1, *[("%.4f" % _v) if _v is not None else "unknown" for _v in (energy,)])
            elif agentic_result:
                energy = agentic_result["ml_features"]["energy_j"]
                progress.info("repetition %d  agentic %s J", rep + 1, *[("%.4f" % _v) if _v is not None else "unknown" for _v in (energy,)])
 
            # Save — pair or single depending on workflow_mode
            # Save — retry path when max_retries > 0, normal path otherwise.
            # Two paths are intentionally separate — never merge them.
            # Retry path: execute_goal() owns run + goal + attempt lifecycle.
            # Normal path: save_pair()/save_single() unchanged — proven stable.
            if args.save_db:
                max_retries = getattr(args, "max_retries", 0)
                if max_retries > 0:
                    # Retry path — execute_goal() drives harness + persistence + goal tracking
                    policy = _retry_coordinator.load_policy(
                        db.db.conn, getattr(args, "policy_name", "default")
                    )
                    # Full task first, so expectation, expected_answer and
                    # category reach scoring and persistence (G86); the keys
                    # execute_goal reads are then set explicitly as before.
                    task_dict = {
                        **task,
                        "id":     task.get("id"),
                        "name":   task.get("name"),
                        "prompt": task_prompt,
                        "meta":   task.get("meta", {}),
                        "tool_graph": task.get("tool_graph"),
                    }
                    # failure_injector from args (set by _apply_failure_injection_section)
                    # Only active when experiment_type=failure_injection + enabled=true
                    failure_injector = getattr(args, "failure_injector", None)
                    if workflow_mode in ("linear", "comparison"):
                        execute_goal(
                            db=db, exp_id=exp_id, hw_id=hw_id,
                            harness=harness, executor=linear,
                            task=task_dict, workflow_type="linear",
                            rep_num=rep + 1, goal_tracker=_goal_tracker,
                            policy=policy, failure_injector=failure_injector,
                            repetitions=repetitions,
                            cache_collector=getattr(args, "cache_collector", None),
                            quality_enabled=getattr(args, "quality_enabled", False),
                        )
                        runs_completed += 1
                    if workflow_mode in ("agentic", "comparison"):
                        execute_goal(
                            db=db, exp_id=exp_id, hw_id=hw_id,
                            harness=harness, executor=agentic,
                            task=task_dict, workflow_type="agentic",
                            rep_num=rep + 1, goal_tracker=_goal_tracker,
                            policy=policy, failure_injector=failure_injector,
                            repetitions=repetitions,
                            cache_collector=getattr(args, "cache_collector", None),
                            quality_enabled=getattr(args, "quality_enabled", False),
                        )
                        runs_completed += 1
                else:
                    # Normal path — save_pair()/save_single() unchanged
                    if workflow_mode == "comparison":
                        runner.save_pair(
                            db, exp_id, hw_id, linear_result, agentic_result, rep + 1,
                            task_id=task.get("id"), task_name=task.get("name"),
                            task_meta=task.get("meta"),
                        )
                        runs_completed += 2
                    elif workflow_mode == "linear" and linear_result:
                        runner.save_single(
                            db, exp_id, hw_id, linear_result, rep + 1, "linear",
                        )
                        runs_completed += 1
                    elif workflow_mode == "agentic" and agentic_result:
                        runner.save_single(
                            db, exp_id, hw_id, agentic_result, rep + 1, "agentic",
                        )
                        runs_completed += 1
 
            if rep < repetitions - 1:
                progress.info("cool down %s s", cool_down)
                from core.observability import status as _obs_status
                _obs_status.wait(cool_down, "cool down")
 
    except (Exception, KeyboardInterrupt) as e:
        logger.error("experiment failed: %s", e, exc_info=True)
        if args.save_db:
            error_msg = str(e) if str(e) else "KeyboardInterrupt (user cancelled)"
            runner.update_status(db, exp_id, "failed", runs_completed, error_msg)
            db.close()
        return all_linear, all_agentic, all_taxes
 
    if args.save_db:
        runs_completed = len(all_linear) + len(all_agentic)
        runner.update_status(db, exp_id, "completed", runs_completed)
        progress.info("experiment %s completed with %s runs", exp_id, runs_completed)
        db.close()
 
    return all_linear, all_agentic, all_taxes
 
 
def _display_results(all_linear: list, all_agentic: list, all_taxes: list, args) -> None:
    """
    Display hardware deep-dive and final statistics.
    Pure display — no computation side effects.
    """
    if args.verbose:
        from core.execution.display_formatter import display_pair_hardware
        display_pair_hardware(
            all_linear, all_agentic, "HARDWARE PARAMETERS DEEP DIVE - PER PAIR"
        )
 
    import numpy as np
    from core.execution.base import calc_stats
 
    linear_energies  = [r["ml_features"]["energy_j"] for r in all_linear]
    agentic_energies = [r["ml_features"]["energy_j"] for r in all_agentic]
    stats = {
        "linear_energy_j":   calc_stats(linear_energies),
        "agentic_energy_j":  calc_stats(agentic_energies),
        "orchestration_tax": calc_stats(all_taxes),
    }
 
    con = get_console()
    con.section("final statistics")
 
    linear_mean = stats["linear_energy_j"]["mean"]
    linear_std  = stats["linear_energy_j"]["std"]
    if not np.isnan(linear_std):
        con.kv("linear energy", "%.4f ± %.4f J" % (linear_mean, linear_std))
    else:
        con.kv("linear energy", "%.4f J" % linear_mean)
 
    agentic_mean = stats["agentic_energy_j"]["mean"]
    agentic_std  = stats["agentic_energy_j"]["std"]
    if not np.isnan(agentic_std):
        con.kv("agentic energy", "%.4f ± %.4f J" % (agentic_mean, agentic_std))
    else:
        con.kv("agentic energy", "%.4f J" % agentic_mean)
 
    tax_mean = stats["orchestration_tax"]["mean"]
    ci_lower = stats["orchestration_tax"]["ci_lower"]
    ci_upper = stats["orchestration_tax"]["ci_upper"]
    if not np.isnan(ci_lower):
        con.kv("orchestration tax", con.style("%.2fx" % tax_mean, "cyan") + "  95%% CI [%.2f, %.2f]" % (ci_lower, ci_upper))
    else:
        con.kv("orchestration tax", con.style("%.2fx" % tax_mean, "cyan"))
    from core.observability import run_report as _run_report
    _run_report.footer()
    con.line(con.style("test complete", "green"))
 
 
def main():
    """
    Entry point — parse, configure, dispatch, display.
    No business logic lives here — only orchestration.
    """
    args = parse_arguments()
    apply_config(args)
    # 39.5.2a: mirror run_experiment.py (sync rule); --debug selects log mode debug.
    from core.observability import setup_logging
    setup_logging("run", cli={"mode": "debug"} if args.debug else None)
 
    if args.debug:
        pass  # 39.5.2e: debug mode is set by setup_logging(cli={"mode": "debug"})
 
    progress.info("A-LEMS experiment harness test")
 
    if args.list_tasks:
        return _list_tasks_and_exit()
 
    from core.safety import hook as _safety_hook
    from core.safety.thermal_guard import GuardRefused as _GuardRefused
    try:
        setup = _setup_experiment(args)
        all_linear, all_agentic, all_taxes = _run_experiment(setup, args)
    except _GuardRefused as exc:
        # The safety guard refused or stopped the work: end cleanly, keep logs and guard records.
        logger.error("safety guard stopped the experiment: %s", exc)
        _safety_hook.close(_safety_hook.halted() or exc.code)
        from core.observability import flush_run_log
        flush_run_log()
        return 1
    _display_results(all_linear, all_agentic, all_taxes, args)
    _safety_hook.close(_safety_hook.halted() or "completed")
    # 39.5.2a: per run logs written after all measurement windows.
    from core.observability import flush_run_log
    flush_run_log()
 
    return 0


if __name__ == "__main__":
    sys.exit(main())
