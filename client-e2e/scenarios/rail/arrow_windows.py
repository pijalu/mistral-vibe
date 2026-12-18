"""Ctrl+X then `s` focuses the subagent list with its button lit; ←→ walk to the next item's surface, the goal item opening its list pane."""

from __future__ import annotations

from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.rail._fixtures import CTRL_X, SETUP, handshake as rail_handshake

__all__ = ["handshake"]

handshake = {**rail_handshake, "goal/queue/list": {"goals": []}}

timeline: Timeline = [
    *SETUP,
    CTRL_X,
    "s",
    take_snapshot("subagents"),
    "\x1b[C",
    take_snapshot("tasks"),
    "\x1b[C",
]

request_methods = {"goal/queue/list"}

screen_contains = ("▶ 1/1 Make the parity suite pass", "Goals")
screen_excludes = ("Main conversation", "Background tasks")
