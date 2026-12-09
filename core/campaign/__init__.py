"""
Campaign runner: runs a whole campaign file unattended on one machine.

The runner is the orchestration authority (steps, retries, checks, server
transitions, journal). It never decides a thermal stop: the workload watchdog
(heatguard) is the safety authority and stops workloads on its own. The runner
talks to the watchdog through the command protocol in watchdog_client.py.

Entry points: `alems campaign run <file>` and `alems campaign status`
(core/cli/cmd_campaign.py).
"""
