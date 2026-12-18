"""`/goal:verify` runs the goal's verify command and shows the result."""

from __future__ import annotations

from e2e.app_server.events import goal, goal_updated
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

_GOAL = goal(verify_command="make test", verify_timeout_ms=30_000)

handshake = {
    **started_with(_GOAL),
    "goal/verify": {
        "goal": _GOAL,
        "verified": True,
        "message": "Verification passed: `make test`",
    },
}
on_request = {"goal/verify": []}

timeline: Timeline = [
    "/goal:verify\r",
    take_snapshot(),
]

screen_contains = ("Verification passed",)
