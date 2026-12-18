"""Ctrl+X then `g` opens the goal list pane from the rail, the same pane `/goal list` opens."""

from __future__ import annotations

from e2e.app_server.events import upcoming_goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.rail._fixtures import CTRL_X, SETUP, handshake as rail_handshake

__all__ = ["handshake"]

_DOCS = upcoming_goal("Write the docs", id="upcoming-1")

handshake = {**rail_handshake, "goal/queue/list": {"goals": [_DOCS]}}

timeline: Timeline = [*SETUP, CTRL_X, "g", take_snapshot("list")]

request_methods = {"goal/queue/list"}

screen_contains = (
    "▶ 1/2 Make the parity suite pass",
    "2/2 Write the docs",
    "e edit  p pause  c clear",
)
