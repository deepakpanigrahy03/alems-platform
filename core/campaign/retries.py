"""
Retry accounting: two separate counters.

Failure recoveries (kills, stalls, memory stops, server failures): per_plan N means at most N
recoveries after the first execution of that plan; per_campaign M across the campaign.
Reaching either stops the campaign.

Thermal interruptions are not failures: they are governed first by the watchdog's own
escalation, plus a campaign limit (max_interruptions, max_elapsed_h). Reaching it pauses the
campaign for operator review without marking any attempt failed or using the failure budget.

Operator cancellation counts nothing. Counters are rebuilt from the journal on restart.
"""
from typing import Any, Dict, List, Optional

FAILURE_CAUSES = ("external_kill", "external_terminate", "memory", "stall", "server")


class RetryBook(object):
    """Both counters, rebuilt from journal records."""

    def __init__(self, per_plan, per_campaign, thermal_max=None, thermal_max_h=None):
        # type: (int, int, Optional[int], Optional[float]) -> None
        self.per_plan, self.per_campaign = per_plan, per_campaign
        self.thermal_max, self.thermal_max_h = thermal_max, thermal_max_h
        self.plan_failures = {}  # type: Dict[str, int]
        self.campaign_failures = 0
        self.thermal_times = []  # type: List[float]

    def record_failure(self, step_id, cause):
        # type: (str, str) -> Optional[str]
        """
        Count one failure recovery.

        Returns:
            None when another recovery is allowed, else the reason the campaign must stop.
        """
        if cause not in FAILURE_CAUSES:
            raise ValueError("not a failure cause: %s" % cause)
        self.plan_failures[step_id] = self.plan_failures.get(step_id, 0) + 1
        self.campaign_failures += 1
        if self.plan_failures[step_id] > self.per_plan:
            return "per-plan recovery limit %d reached for %s" % (self.per_plan, step_id)
        if self.campaign_failures > self.per_campaign:
            return "per-campaign recovery limit %d reached" % self.per_campaign
        return None

    def record_thermal(self, wall_s):
        # type: (float) -> Optional[str]
        """
        Count one thermal interruption (never a failure).

        Returns:
            None to continue, else the reason to pause the campaign for operator review.
        """
        self.thermal_times.append(wall_s)
        if self.thermal_max is not None and len(self.thermal_times) > self.thermal_max:
            return "thermal interruption limit %d reached" % self.thermal_max
        if self.thermal_max_h is not None and len(self.thermal_times) > 1:
            span_h = (self.thermal_times[-1] - self.thermal_times[0]) / 3600.0
            if span_h > self.thermal_max_h:
                return "thermal interruptions spread over %.1f h (limit %.1f h)" % (span_h, self.thermal_max_h)
        return None

    def replay(self, records):
        # type: (List[Dict[str, Any]]) -> None
        """Rebuild counters from journal records after a restart."""
        for r in records:
            if r.get("kind") == "recovery_counted":
                self.plan_failures[r["step_id"]] = self.plan_failures.get(r["step_id"], 0) + 1
                self.campaign_failures += 1
            elif r.get("kind") == "thermal_counted":
                self.thermal_times.append(r["wall_ns"] / 1e9)
