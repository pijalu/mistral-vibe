"""Typing /goal <objective> with an active goal offers queue-front, queue-back, replace, cancel."""

from __future__ import annotations

from e2e.app_server.events import goal, goal_updated
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

_NEW = goal(
    objective="Write the docs", token_budget=None, tokens_used=0, time_used_seconds=0
)

handshake = {**started_with(goal()), "goal/set": {"goal": _NEW}}
on_request = {
    "goal/set": [goal_updated(_NEW)],
    "goal/queue/append": [goal_updated(_NEW)],
}

_DOWN = "\x1b[B"

timeline: Timeline = [
    "/goal Write the docs\r",
    take_snapshot(),
    _DOWN,
    _DOWN,
    take_snapshot(),
]

screen_contains = ("▶ goal", "Queue at front", "Queue at back", "Replace", "Cancel")
