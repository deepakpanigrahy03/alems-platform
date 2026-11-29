"""
alems_sdk.schedule: contract for schedule builders run by the scheduled runner.

A schedule builder turns a profile's schedule block into a seeded queue of
items (blocks of goals). The scheduled runner owns execution, the campaign
records, resume, the ledger, the safety guard and validity reruns; a builder
only builds the queue and declares the run values its design needs.
Builders register under the entry point group alems.harness.schedules and
import only alems_sdk. Zero imports from core or scripts (INV-14).

A profile chooses its builder with schedule.builder; a profile without one
uses schedules.default_builder from config/run_settings.yaml.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

SCHEDULE_CONTRACT_VERSION = 1
GROUP = "alems.harness.schedules"
# Run values a builder may declare as defaults; a profile's study block overrides each.
DEFAULT_KEYS = ("experiment_type", "workflow_mode", "quality_enabled", "max_retries", "country",
                "prepare", "classifier")


class ScheduleBuilderABC(ABC):
    """One study design: builds the queue and declares its default run values."""

    NAME = ""                                   # entry point name, also written to the ledger
    CONTRACT_VERSION = SCHEDULE_CONTRACT_VERSION
    ARM_FIXED = "fixed"                         # option arm that runs without a decider
    DEFAULTS = {}                               # type: Dict[str, Any]

    @abstractmethod
    def build_queue(self, sched, families=None):
        # type: (Dict[str, Any], Optional[List[str]]) -> List[Dict[str, Any]]
        """Seeded queue: items with id, kind, position and goals; the same input gives the same queue."""

    @abstractmethod
    def count_goals(self, queue):
        # type: (List[Dict[str, Any]]) -> Dict[str, int]
        """Goal counts of a queue, for the progress line."""

    @abstractmethod
    def parse_option(self, opt):
        # type: (str) -> Tuple[str, str]
        """An option 'policy@arm' as (policy, arm); arm is ARM_FIXED when absent."""


def check_builder(cls):
    # type: (Any) -> List[str]
    """Problems with a builder class before it is used (an empty list when it fits the contract)."""
    problems = []
    if not (isinstance(cls, type) and issubclass(cls, ScheduleBuilderABC)):
        return ["%r is not a ScheduleBuilderABC subclass" % (cls,)]
    if getattr(cls, "CONTRACT_VERSION", None) != SCHEDULE_CONTRACT_VERSION:
        problems.append("%s: contract version %r, this SDK has %d"
                        % (cls.__name__, getattr(cls, "CONTRACT_VERSION", None), SCHEDULE_CONTRACT_VERSION))
    if not cls.NAME:
        problems.append("%s: NAME is empty" % cls.__name__)
    unknown = sorted(set(cls.DEFAULTS) - set(DEFAULT_KEYS))
    if unknown:
        problems.append("%s: unknown DEFAULTS keys %s" % (cls.__name__, ", ".join(unknown)))
    return problems


def resolve_run_values(builder, study):
    # type: (ScheduleBuilderABC, Dict[str, Any]) -> Dict[str, Any]
    """
    The builder's DEFAULTS overridden by the profile's study block, for every DEFAULT_KEYS entry.

    Raises:
        ValueError naming the keys neither the builder nor the profile supplies.
    """
    out = dict(builder.DEFAULTS)
    out.update({k: study[k] for k in DEFAULT_KEYS if study.get(k) is not None})
    missing = [k for k in DEFAULT_KEYS if out.get(k) is None]
    if missing:
        raise ValueError("schedule builder %s and the profile's study block give no value for %s"
                         % (builder.NAME, ", ".join(missing)))
    return out


def conformance_problems(builder, sched):
    # type: (ScheduleBuilderABC, Dict[str, Any]) -> List[str]
    """
    Behaviour checks for a builder on a sample schedule block: the same input gives the same queue,
    item ids are unique, and every item carries id, kind, position and goals.
    """
    a, b = builder.build_queue(sched), builder.build_queue(sched)
    problems = []
    if [i.get("id") for i in a] != [i.get("id") for i in b] or a != b:
        problems.append("the same schedule gave two different queues")
    ids = [i.get("id") for i in a]
    if len(ids) != len(set(ids)):
        problems.append("item ids are not unique")
    for i in a:
        missing = [k for k in ("id", "kind", "position", "goals") if k not in i]
        if missing:
            problems.append("item %s lacks %s" % (i.get("id"), ", ".join(missing)))
            break
    return problems
