"""Pressing `v` in the goal detail panel with a verify command asks before disabling."""

from __future__ import annotations

from e2e.app_server.events import goal, goal_updated
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

_GOAL = goal(verify_command="make test")
_DISABLED = goal(verify_command="make test", verify_disabled=True)

handshake = {**started_with(_GOAL), "goal/set": {"goal": _DISABLED}}
on_request = {"goal/set": [goal_updated(_DISABLED)]}

timeline: Timeline = [
    "/goal\r",  # Open the detail panel.
    "v",  # Press v to toggle verify.
    take_snapshot(),
]

screen_contains = ("Disable verification", "Disable", "Cancel")
