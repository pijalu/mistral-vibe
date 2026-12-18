"""`/goal:manage` opens the unified goal list, an alias of `/goal list`."""

from __future__ import annotations

from e2e.app_server.events import goal, upcoming_goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

handshake = {
    **started_with(goal()),
    "goal/queue/list": {
        "goals": [
            upcoming_goal("Write the docs", id="upcoming-1"),
            upcoming_goal("Fix the bug", id="upcoming-2"),
            upcoming_goal("Add tests", id="upcoming-3"),
        ],
    },
}

_DOWN = "\x1b[B"

timeline: Timeline = [
    "/goal:manage\r",
    take_snapshot(),
    _DOWN,
    take_snapshot(),
]

request_methods = {"goal/queue/list"}

screen_contains = (
    "Goals",
    "▶ 1/4 Make the parity suite pass",
    "2/4 Write the docs",
    "3/4 Fix the bug",
    "4/4 Add tests",
)
