"""Ctrl+X letters the rail over an open window; a letter switches to its item's surface and the letters go away."""

from __future__ import annotations

from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.rail._fixtures import CTRL_X, SETUP, handshake as rail_handshake

__all__ = ["handshake"]

handshake = {**rail_handshake, "goal/queue/list": {"goals": []}}

timeline: Timeline = [*SETUP, CTRL_X, "t", CTRL_X, take_snapshot("letters"), "g"]

request_methods = {"goal/queue/list"}

screen_contains = ("▪ 2 tasks · ▶ goal 4m · ≡ 1/3", "▶ 1/1 Make the parity suite pass")
screen_excludes = ("Todo 1/3", "t 1/3")
