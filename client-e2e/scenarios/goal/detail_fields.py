"""`/goal` shows the goal's name, completion criterion, and todo summary."""

from __future__ import annotations

from e2e.app_server.events import goal
from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.goal._fixtures import started_with

handshake = started_with(
    goal(
        objective="Fix the parser and add tests",
        name="happy.fox",
        completion_criterion="All parser tests pass on CI",
        todos=[
            {"id": "t1", "title": "Fix tokenizer", "status": "done"},
            {"id": "t2", "title": "Fix parser", "status": "in_progress"},
            {"id": "t3", "title": "Add tests", "status": "pending"},
        ],
    )
)

timeline: Timeline = ["/goal\r", take_snapshot()]

screen_contains = ("happy.fox", "Done when", "All parser tests pass", "Todos", "2/3 pending")
