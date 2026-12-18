"""`/goal` on a blocked goal shows what it needs to resume."""

from __future__ import annotations

from e2e.app_server.events import goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

handshake = started_with(
    goal(
        status="blocked",
        objective="Deploy to production",
        status_reason="model",
        terminal_expectation="User provides production credentials",
    )
)

timeline: Timeline = ["/goal\r", take_snapshot()]

screen_contains = ("Needs", "User provides production credentials")
