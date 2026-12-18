"""Durable FIFO queue of upcoming goals (ADR 0027).

Persisted to ``upcoming-goals.json`` beside the session. The queue head
auto-promotes when the active goal completes. Cancellation promotes the head
as PAUSED — it never auto-starts. All writes are atomic.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import secrets
from typing import Any, Literal

from pydantic import BaseModel, Field

from vibe.app_server.models import UpcomingGoal
from vibe.observability.logging import logger
from vibe.utils.io import atomic_replace, file_write_lock, read_safe

__all__ = ["QUEUE_FILENAME", "GoalQueueStore", "UpcomingGoalInput", "read_stored_queue"]

QUEUE_FILENAME = "upcoming-goals.json"
_QUEUE_VERSION = 1


class UpcomingGoalInput(BaseModel):
    """Fields needed to enqueue a goal."""

    objective: str
    goal_id: str | None = None
    completion_criterion: str | None = None
    verify_command: str | None = None
    verify_timeout_ms: int | None = None
    fresh_context: bool = False
    handover: str | None = None
    name: str | None = None
    token_budget: int | None = None
    cost_budget_usd: float | None = None
    verify_disabled: bool = False
    pause_after_complete: bool = False
    kind: str = ""
    turn_budget: int | None = None
    wall_clock_budget_ms: int | None = None
    tokens_used: int = 0
    time_used_seconds: int = 0
    turns_used: int = 0


class _QueueFile(BaseModel):
    version: int = _QUEUE_VERSION
    goals: list[UpcomingGoal] = Field(default_factory=list)


def read_stored_queue(path: Path) -> list[UpcomingGoal]:
    """Best-effort read for listings, which answer without a live store."""
    try:
        if not path.exists():
            return []
        raw = read_safe(path, raise_on_error=True).text
        return _QueueFile.model_validate_json(raw).goals
    except Exception:
        return []


def _to_upcoming_goal(input: UpcomingGoalInput, *, now_ms: int) -> UpcomingGoal:
    return UpcomingGoal(
        id=input.goal_id or f"goal-{secrets.token_hex(8)}",
        name=input.name,
        objective=input.objective,
        completion_criterion=input.completion_criterion,
        verify_command=input.verify_command,
        verify_timeout_ms=input.verify_timeout_ms,
        fresh_context=input.fresh_context,
        handover=input.handover,
        token_budget=input.token_budget,
        cost_budget_usd=input.cost_budget_usd,
        verify_disabled=input.verify_disabled,
        pause_after_complete=input.pause_after_complete,
        kind=input.kind,
        turn_budget=input.turn_budget,
        wall_clock_budget_ms=input.wall_clock_budget_ms,
        tokens_used=input.tokens_used,
        time_used_seconds=input.time_used_seconds,
        turns_used=input.turns_used,
        created_at_ms=now_ms,
        updated_at_ms=now_ms,
    )


class GoalQueueStore:
    """Durable FIFO of upcoming goals, persisted to ``upcoming-goals.json``."""

    def __init__(
        self,
        path: Path,
        *,
        persistent: bool | Callable[[], bool] = True,
        on_change: Callable[[list[UpcomingGoal]], None] | None = None,
    ) -> None:
        self._path = path
        self._on_change = on_change
        self._persistent: Callable[[], bool]
        if isinstance(persistent, bool):
            # A plain bool stays accepted; a callable is evaluated at each
            # load and save, like the goal store's.
            self._persistent = lambda: persistent
        else:
            self._persistent = persistent
        self._goals: list[UpcomingGoal] = []
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._persistent() or not self._path.exists():
            return
        try:
            text = read_safe(self._path).text
        except OSError:
            logger.warning("Could not read the goal queue at %s", self._path)
            return
        try:
            queue_file = _QueueFile.model_validate_json(text)
        except ValueError:
            self._quarantine()
            return
        if queue_file.version > _QUEUE_VERSION:
            # Written by a newer build: never misread it as this version.
            self._quarantine()
            return
        self._goals = queue_file.goals

    def _quarantine(self) -> None:
        """Rename an unreadable queue file aside; the queue starts empty."""
        quarantine_path = self._path.with_name(
            f"{self._path.stem}.corrupt-{secrets.token_hex(4)}{self._path.suffix}"
        )
        try:
            self._path.replace(quarantine_path)
        except OSError:
            logger.warning("Could not quarantine the goal queue at %s", self._path)
            return
        logger.warning("Quarantined an unreadable goal queue at %s", quarantine_path)

    async def _save(self) -> None:
        if not self._persistent():
            return
        data = _QueueFile(goals=self._goals).model_dump(mode="json")
        async with file_write_lock(self._path):
            await atomic_replace(self._path, json.dumps(data, indent=2))

    def _changed(self) -> None:
        """Tell the listener the queue moved, with its new whole value."""
        if self._on_change is not None:
            self._on_change(list(self._goals))

    def read(self) -> list[UpcomingGoal]:
        """Current queued goals in order."""
        self._load()
        return list(self._goals)

    async def append(
        self, input: UpcomingGoalInput, *, now_ms: int
    ) -> list[UpcomingGoal]:
        """Add a goal to the back of the queue."""
        self._load()
        self._goals.append(_to_upcoming_goal(input, now_ms=now_ms))
        await self._save()
        self._changed()
        return list(self._goals)

    async def prepend(
        self, input: UpcomingGoalInput, *, now_ms: int
    ) -> list[UpcomingGoal]:
        """Add a goal to the front of the queue (promoted next)."""
        self._load()
        self._goals.insert(0, _to_upcoming_goal(input, now_ms=now_ms))
        await self._save()
        self._changed()
        return list(self._goals)

    async def remove(
        self, goal_id: str
    ) -> tuple[list[UpcomingGoal], UpcomingGoal | None]:
        """Remove a goal by ID. Returns (remaining, removed)."""
        self._load()
        removed: UpcomingGoal | None = None
        remaining: list[UpcomingGoal] = []
        for g in self._goals:
            if g.id == goal_id:
                removed = g
            else:
                remaining.append(g)
        if removed is not None:
            self._goals = remaining
            await self._save()
            self._changed()
        return list(self._goals), removed

    async def move(
        self, goal_id: str, direction: Literal["up", "down"]
    ) -> list[UpcomingGoal]:
        """Move a queued goal up or down by one position."""
        self._load()
        for i, g in enumerate(self._goals):
            if g.id == goal_id:
                moved = False
                if direction == "up" and i > 0:
                    self._goals[i], self._goals[i - 1] = (
                        self._goals[i - 1],
                        self._goals[i],
                    )
                    moved = True
                elif direction == "down" and i < len(self._goals) - 1:
                    self._goals[i], self._goals[i + 1] = (
                        self._goals[i + 1],
                        self._goals[i],
                    )
                    moved = True
                await self._save()
                if moved:
                    self._changed()
                break
        return list(self._goals)

    async def promote_to_front(self, goal_id: str) -> list[UpcomingGoal]:
        """Move an existing entry to the head, preserving its ID."""
        self._load()
        for i, g in enumerate(self._goals):
            if g.id == goal_id:
                self._goals.insert(0, self._goals.pop(i))
                await self._save()
                self._changed()
                break
        return list(self._goals)

    async def pop_front(self) -> UpcomingGoal | None:
        """Remove and return the head of the queue."""
        self._load()
        if not self._goals:
            return None
        goal = self._goals.pop(0)
        await self._save()
        self._changed()
        return goal

    async def clear(self) -> list[UpcomingGoal]:
        """Remove every queued goal. Returns the cleared goals."""
        self._load()
        cleared = list(self._goals)
        self._goals = []
        await self._save()
        if cleared:
            self._changed()
        return cleared

    async def set_handover(self, goal_id: str, note: str | None) -> list[UpcomingGoal]:
        """Replace a queued goal's continuity note."""
        self._load()
        for i, g in enumerate(self._goals):
            if g.id == goal_id:
                self._goals[i] = g.model_copy(update={"handover": note})
                await self._save()
                self._changed()
                break
        return list(self._goals)

    async def update(
        self, goal_id: str, fields: dict[str, Any], *, now_ms: int
    ) -> tuple[list[UpcomingGoal], UpcomingGoal | None]:
        """Update a queued goal's fields. Returns (goals, updated); an unknown
        id is a no-op returning None, like remove.
        """
        self._load()
        updated: UpcomingGoal | None = None
        for i, g in enumerate(self._goals):
            if g.id == goal_id:
                updated = g.model_copy(update={**fields, "updated_at_ms": now_ms})
                self._goals[i] = updated
                await self._save()
                self._changed()
                break
        return list(self._goals), updated

    async def restore(self, item: UpcomingGoal) -> list[UpcomingGoal]:
        """Put a removed goal back at the front of the queue."""
        self._load()
        self._goals.insert(0, item)
        await self._save()
        self._changed()
        return list(self._goals)

    def __len__(self) -> int:
        self._load()
        return len(self._goals)
