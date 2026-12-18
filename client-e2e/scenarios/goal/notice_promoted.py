"""A promoted goal shows its notice; the rail chip reads starting until a turn runs it."""

from __future__ import annotations

from e2e.app_server.events import (
    assistant_msg,
    entry_added,
    goal,
    goal_notice,
    goal_updated,
    turn_completed,
    turn_started,
    user_msg,
)
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

_PROMOTED = goal(objective="Write the docs", tokens_used=0, time_used_seconds=0)
_PROMOTED["goalId"] = "upcoming-1"
_RUNNING = goal(objective="Write the docs", time_used_seconds=240)
_RUNNING["goalId"] = "upcoming-1"

handshake = started_with(goal())

timeline: Timeline = [
    "ship it\r",
    turn_started(),
    user_msg("ship it"),
    assistant_msg("All done."),
    turn_completed(),
    goal_updated(_PROMOTED),
    entry_added(
        goal_notice(
            "promoted",
            "Goal promoted: Write the docs",
            objective="Write the docs",
            tokens_used=0,
            time_used_seconds=0,
        )
    ),
    take_snapshot(),
    "keep going\r",
    turn_started(),
    user_msg("keep going"),
    goal_updated(_RUNNING),
    take_snapshot(),
]

screen_contains = ("◆ Goal promoted · Write the docs", "▶ goal 4m")
screen_excludes = ("does not support goals",)
