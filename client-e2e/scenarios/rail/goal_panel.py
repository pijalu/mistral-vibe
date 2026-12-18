"""Ctrl+X then `g` opens the goal list pane; Esc closes it back to the rail on the goal."""

from __future__ import annotations

from e2e.app_server.scenario import Timeline
from scenarios.rail._fixtures import CTRL_X, ESCAPE, SETUP, handshake as rail_handshake

__all__ = ["handshake"]

handshake = {**rail_handshake, "goal/queue/list": {"goals": []}}

timeline: Timeline = [*SETUP, CTRL_X, "g", ESCAPE]

request_methods = {"goal/queue/list"}

screen_contains = ("b 2 tasks", "g goal 4m")
screen_excludes = ("Make the parity suite pass", "Goals")
