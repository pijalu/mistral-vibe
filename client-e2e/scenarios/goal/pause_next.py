"""`/goal:pause:next` arms pause-after-complete via goal/set."""

from __future__ import annotations

from e2e.app_server.events import goal, goal_updated
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

_ARMED = goal(pause_after_complete=True)

handshake = {**started_with(goal()), "goal/set": {"goal": _ARMED}}
on_request = {"goal/set": [goal_updated(_ARMED)]}

timeline: Timeline = [
    "/goal:pause:next\r",
    take_snapshot(),
]

screen_contains = ("▶ goal",)
