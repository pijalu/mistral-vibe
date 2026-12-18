"""A paused goal reads `‖ goal paused` on the rail; the list opened from the rail shows it paused."""

from __future__ import annotations

from e2e.app_server.events import goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with
from scenarios.rail._fixtures import CTRL_X, ESCAPE, SETUP

handshake = {
    **started_with(goal("paused", status_reason="user")),
    "goal/queue/list": {"goals": []},
}

timeline: Timeline = [*SETUP, CTRL_X, "g", take_snapshot("list"), ESCAPE]

request_methods = {"goal/queue/list"}

screen_contains = ("g goal paused",)
