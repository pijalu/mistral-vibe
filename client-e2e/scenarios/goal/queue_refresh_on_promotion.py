"""A server-pushed promotion re-pulls the cached queue without an explicit /goal list."""

from __future__ import annotations

from e2e.app_server.events import (
    assistant_msg,
    entry_added,
    goal,
    goal_notice,
    goal_updated,
    turn_completed,
    turn_started,
    upcoming_goal,
    user_msg,
)
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

_DOCS = upcoming_goal("Write the docs", id="upcoming-1")
_BUG = upcoming_goal("Fix the bug", id="upcoming-2")

_PROMOTED = goal(objective="Write the docs", tokens_used=0, time_used_seconds=0)
_PROMOTED["goalId"] = "upcoming-1"

handshake = {
    **started_with(goal()),
    "goal/queue/append": [{"goals": [_DOCS]}, {"goals": [_DOCS, _BUG]}],
    # The attach re-pull sees the empty queue; the promotion re-pulls see the rest.
    "goal/queue/list": [
        {"goals": []},
        {"goals": [_BUG], "activeGoal": _PROMOTED},
    ],
}

timeline: Timeline = [
    "/goal:next Write the docs\r",
    "/goal:next Fix the bug\r",
    take_snapshot(),
    "ship it\r",
    turn_started(),
    user_msg("ship it"),
    assistant_msg("All done."),
    turn_completed(),
    # The server auto-promotes the queue head: a patch and its notice, no /goal list.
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
]

request_methods = {"goal/queue/append", "goal/queue/list"}

screen_contains = (
    "◆ Goal promoted · Write the docs",
    "▶ goal · starting",
    "starting · 1/2",
)
screen_excludes = ("1 queued", "2 queued")
