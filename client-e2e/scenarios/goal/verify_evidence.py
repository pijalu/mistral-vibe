"""A completed goal with verify evidence shows the command, result, and output."""

from __future__ import annotations

from e2e.app_server.events import goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

handshake = started_with(
    goal(
        status="complete",
        objective="Make CI green",
        verify_command="make test",
        last_verify={
            "command": "make test",
            "output": "all 42 tests passed",
            "durationMs": 1250,
            "timeoutMs": 30000,
            "passed": True,
            "timedOut": False,
        },
    )
)

timeline: Timeline = ["/goal\r", take_snapshot()]

screen_contains = ("Verify", "make test", "passed", "all 42 tests passed")
