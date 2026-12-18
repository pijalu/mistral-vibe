"""A click on the rail's goal chip opens the goal list pane, exactly as `/goal list` does; a second click closes it."""

from __future__ import annotations

from e2e.app_server.events import upcoming_goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.rail._fixtures import SETUP, handshake as rail_handshake

__all__ = ["handshake"]

_DOCS = upcoming_goal("Write the docs", id="upcoming-1")

handshake = {**rail_handshake, "goal/queue/list": {"goals": [_DOCS]}}

# The goal chip on rail row 36 (1-based SGR coordinates); with the pane open the rail rises to row 33.
_CLICK_GOAL = "\x1b[<0;90;36M\x1b[<0;90;36m"
_CLICK_GOAL_OPEN = "\x1b[<0;90;33M\x1b[<0;90;33m"

timeline: Timeline = [
    *SETUP,
    _CLICK_GOAL,
    take_snapshot("list"),
    _CLICK_GOAL_OPEN,
    take_snapshot("closed"),
    _CLICK_GOAL,
    take_snapshot("reopened"),
]

request_methods = {"goal/queue/list"}

screen_contains = (
    "▶ 1/2 Make the parity suite pass",
    "2/2 Write the docs",
    "e edit  p pause  c clear",
)
