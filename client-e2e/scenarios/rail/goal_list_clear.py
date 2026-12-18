"""From the goal list opened on the rail, Enter then `c` confirms and clears the active goal."""

from __future__ import annotations

from e2e.app_server.events import goal_updated
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.rail._fixtures import CTRL_X, SETUP, handshake as rail_handshake

handshake = {
    **rail_handshake,
    "goal/queue/list": {"goals": []},
    "goal/clear": {"cleared": True},
}
on_request = {"goal/clear": [goal_updated(None)]}

timeline: Timeline = [*SETUP, CTRL_X, "g", "\r", "c", "\r", take_snapshot("cleared")]

request_methods = {"goal/queue/list", "goal/clear"}

screen_excludes = ("Make the parity suite pass", "goal 4m")
