"""A server-pushed /goalQueue patch updates the chip's queue count with no fetch."""

from __future__ import annotations

from e2e.app_server.events import (
    assistant_msg,
    goal,
    goal_queue_updated,
    turn_completed,
    turn_started,
    upcoming_goal,
    user_msg,
)
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

handshake = {
    **started_with(goal()),
    # The attach re-pull answers empty; the push itself must need no fetch.
    "goal/queue/list": {"goals": []},
}

timeline: Timeline = [
    "ship it\r",
    turn_started(),
    user_msg("ship it"),
    # The model queues a goal mid-turn; the server pushes the queue whole.
    goal_queue_updated([upcoming_goal("Write the docs", id="upcoming-1")]),
    assistant_msg("All done."),
    turn_completed(),
    take_snapshot("after"),
]

request_methods = {"goal/queue/list"}

screen_contains = ("▶ goal 4m · 1/2",)
screen_excludes = ("does not support goals",)
