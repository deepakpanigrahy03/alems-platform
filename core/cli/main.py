# core/cli/main.py
# Console entry point for the alems command (SPEC_39_1 section 8a).
# scripts/alems (bash) activates the venv and delegates here for Python subcommands.
# Existing bash subcommands (dev pull, dev sync, dev status, dev install,
# run, measure, report) are NOT handled here; they stay in scripts/alems.
from __future__ import annotations

import sys
from typing import List, Optional


# Registry of Python subcommand handlers.
# Key: first-level subcommand string (e.g. "lock", "dev").
# Value: callable(argv: List[str]) -> int
_COMMANDS: dict = {}


def register(name: str):
    """Decorator to register a subcommand handler under `name`."""
    def _decorator(fn):
        _COMMANDS[name] = fn
        return fn
    return _decorator


def main(argv: Optional[List[str]] = None) -> int:
    """
    Entry point called by the `alems` console script.

    Dispatch to registered Python subcommand or print help.
    """
    if argv is None:
        argv = sys.argv[1:]

    # 39.5.2a: global logging options are consumed only before the command word.
    argv, log_cli = _pop_logging_options(argv)
    from core.observability import setup_logging
    try:
        setup_logging("cli", cli=log_cli)
    except ValueError as exc:
        # C-CLI rule 3: an invalid option value is a usage error.
        print(f"alems: {exc}", file=sys.stderr)
        return 2

    # Lazy-import subcommands so they register themselves.
    _load_builtin_commands()

    if not argv or argv[0] in ("-h", "--help"):
        _print_help()
        return 0

    cmd = argv[0]
    handler = _COMMANDS.get(cmd)
    if handler is None:
        # Unknown command: let the bash wrapper handle it (run, measure, etc.)
        # This path is reached only when invoked directly via Python entry point.
        print(f"alems: unknown command '{cmd}'", file=sys.stderr)
        print("Run 'alems --help' for usage.", file=sys.stderr)
        return 1

    return handler(argv[1:])


def _pop_logging_options(argv: List[str]):
    """
    Remove leading global logging options (C-CLI global options).

    Only options before the first non option word are consumed, so a
    subcommand's own --verbose is never taken.

    Returns:
        (remaining argv, cli layer dict for setup_logging)
    """
    layer: dict = {}
    rest = list(argv)
    while rest and rest[0].startswith("--"):
        opt = rest[0]
        if opt == "--quiet":
            layer["mode"] = "quiet"
        elif opt == "--verbose":
            layer["mode"] = "verbose"
        elif opt in ("--log-level", "--log-components") and len(rest) > 1:
            key = "level" if opt == "--log-level" else "components"
            layer[key] = rest[1]
            rest.pop(0)
        else:
            break  # not ours (for example --help); leave for dispatch
        rest.pop(0)
    return rest, layer


def _load_builtin_commands() -> None:
    """Register built-in command handlers directly."""
    from core.cli.cmd_lock import handle_lock
    from core.cli.cmd_dev import handle_dev
    from core.cli.cmd_sandbox import handle_sandbox
    from core.cli.cmd_engine import handle_engine
    from core.cli.cmd_run import handle_run
    from core.cli.cmd_plugins import handle_plugins
    from core.cli.cmd_sequence import handle_sequence
    from core.cli.cmd_campaign import handle_campaign
    from core.cli.cmd_profile import handle_profile
    from core.cli.cmd_thermal import handle_thermal
    from core.cli.cmd_validate import handle_validate
    from core.cli.cmd_show import handle_show
    from core.cli.cmd_rescore import handle_rescore
    _COMMANDS["lock"] = handle_lock
    _COMMANDS["dev"] = handle_dev
    _COMMANDS["sandbox"] = handle_sandbox
    _COMMANDS["engine"] = handle_engine
    _COMMANDS["run"] = handle_run
    _COMMANDS["plugins"] = handle_plugins
    _COMMANDS["sequence"] = handle_sequence
    _COMMANDS["campaign"] = handle_campaign
    _COMMANDS["thermal"] = handle_thermal
    _COMMANDS["rescore"] = handle_rescore
    _COMMANDS["profile"] = handle_profile
    _COMMANDS["validate"] = handle_validate
    _COMMANDS["show"] = handle_show


def _print_help() -> None:
    print(
        "alems <command> [args]\n"
        "\n"
        "Python commands (this entry point):\n"
        "  lock show       Print the version lock for the current install and store\n"
        "  dev golden      Golden verification system (capture, check, rebaseline)\n"
        "\n"
        "Bash commands (scripts/alems):\n"
        "  dev pull        git pull + auto-sync schema and configs\n"
        "  dev sync        Sync schema/configs without pulling\n"
        "  dev status      Show platform, DB, branch, schema version\n"
        "  dev install     Run full install\n"
        "  run <task-id>   Run an experiment\n"
        "  measure         Run energy measurement baseline\n"
        "  report          Generate experiment report\n"
        "\n"
        "Scope: project-scoped commands print the resolved project on the first output line.\n"
        "Project resolution is implemented in phase 39.2; until then path_loader is used.\n"
    )


if __name__ == "__main__":
    sys.exit(main())
