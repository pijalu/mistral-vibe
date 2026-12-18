"""`/goal list` opens the goal pane: every goal as (position/total), navigable and editable."""

from __future__ import annotations

from e2e.app_server.events import goal, upcoming_goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

_DOCS = upcoming_goal("Write the docs", id="upcoming-1")
_BUG = upcoming_goal(
    "Fix the bug", id="upcoming-2", token_budget=50_000, handover="The fix is in the parser"
)
_BUG_EDITED = upcoming_goal(
    "Fix the bug now",
    id="upcoming-2",
    token_budget=50_000,
    handover="The fix is in the parser",
)

handshake = {
    **started_with(goal()),
    # The attach re-pull answers first, then each `/goal list`; the last repeats.
    "goal/queue/list": [
        {"goals": [_DOCS, _BUG]},
        {"goals": [_DOCS, _BUG]},
        {"goals": [_DOCS, _BUG_EDITED]},
    ],
    "goal/queue/update": {"goals": [_DOCS, _BUG_EDITED]},
}

_ESC = "\x1b[27u"

timeline: Timeline = [
    "/goal list\r",
    take_snapshot("list"),
    "j",
    take_snapshot("second-row"),
    "j",
    "\r",
    take_snapshot("queued-detail"),
    _ESC,
    "e",
    " now",
    take_snapshot("edit"),
    "\r",
    take_snapshot("saved"),
    "/goal list\r",
    take_snapshot("reopened"),
    _ESC,
]

request_methods = {"goal/queue/list", "goal/queue/update"}

screen_contains = ("goal 4m · 1/3",)
screen_excludes = ("▶ 1/3 Make the parity suite pass",)
