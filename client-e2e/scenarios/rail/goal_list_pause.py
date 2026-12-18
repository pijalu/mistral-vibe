"""`p` on the goal list opened from the rail pauses the selected goal; the row reads paused."""

from __future__ import annotations

from e2e.app_server.events import goal, goal_updated
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.rail._fixtures import CTRL_X, SETUP, handshake as rail_handshake

_PAUSED = goal("paused", status_reason="user")

handshake = {
    **rail_handshake,
    "goal/queue/list": {"goals": []},
    "goal/set": {"goal": _PAUSED},
}
on_request = {"goal/set": [goal_updated(_PAUSED)]}

timeline: Timeline = [*SETUP, CTRL_X, "g", "p", take_snapshot("paused")]

request_methods = {"goal/queue/list", "goal/set"}

screen_contains = ("‖ goal paused", "r resume")
