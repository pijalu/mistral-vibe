"""Tests for the goal life-cycle telemetry events (ADR 0008).

The eight ``vibe.goal_*`` events fire through the host-hook seam: the
controller calls ``GoalHost.record_goal_event``, ``UnifiedGoalHost`` forwards
to the session hooks, and the adapter routes each event to its typed
``TelemetryClient.send_goal_*`` method. Properties carry ids, counts and
statuses only — never objective text or other user content.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from vibe.app_server._goal import GoalChange, GoalController
from vibe.app_server._goal_judge import JudgeInput, JudgeVerdict
from vibe.app_server._goal_notices import GoalNotice
from vibe.app_server._goal_queue import (
    QUEUE_FILENAME,
    GoalQueueStore,
    UpcomingGoalInput,
)
from vibe.app_server._goal_store import UnifiedGoalStore
from vibe.app_server._goal_verify import VerifyCommandExecutor, VerifyOutcome
from vibe.app_server._unified_goal import UnifiedSessionGoal
from vibe.app_server.models import (
    DoneGateMode,
    GoalStatus,
    GoalStatusReason,
    JsonPatchOperation,
)

_SESSION_ID = "session-1"


@dataclass
class _FakeHost:
    """GoalHost fake capturing record_goal_event calls."""

    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def require_session(self, session_id: str) -> None: ...

    def goals_available(self) -> bool:
        return True

    def max_token_budget(self) -> int | None:
        return None

    def cost_budget_available(self) -> bool:
        return True

    def goal_changed(self, change: GoalChange) -> None: ...

    def record_goal_event(self, name: str, properties: dict[str, Any]) -> None:
        self.events.append((name, properties))


class _FakeHooks:
    """GoalSessionHooks fake capturing record_goal_event calls."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def publish_goal_patch(self, patch: tuple[JsonPatchOperation, ...]) -> None: ...

    def publish_goal_queue_patch(
        self, patch: tuple[JsonPatchOperation, ...]
    ) -> None: ...

    def publish_notice(self, message: str) -> None: ...

    async def tell_model(self, note: str) -> None: ...

    def record_goal_event(self, name: str, properties: dict[str, Any]) -> None:
        self.events.append((name, properties))

    async def record_goal_notice(
        self, notice: GoalNotice, turn_id: str | None
    ) -> None: ...

    def goal_notice_recorded(self, goal_id: str, event: str) -> bool:
        return False


class _FakeVerifyExecutor(VerifyCommandExecutor):
    """Canned verify outcome."""

    def __init__(self, outcome: VerifyOutcome) -> None:
        super().__init__(default_timeout_ms=1000)
        self._outcome = outcome

    async def verify(
        self, command: str, *, timeout_ms: int = 0, cwd: str | None = None
    ) -> VerifyOutcome:
        return self._outcome


class _FailingJudge:
    async def judge(self, input: JudgeInput) -> JudgeVerdict:
        raise RuntimeError("Judge model unavailable")


def _store(tmp_path: Path) -> UnifiedGoalStore:
    return UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: True)


def _session_goal(session_dir: Path, hooks: _FakeHooks) -> UnifiedSessionGoal:
    return UnifiedSessionGoal(
        session_dir,
        hooks=hooks,
        require_session=lambda _session_id: None,
        available=lambda: True,
        max_token_budget=lambda: None,
        cost_budget_available=lambda: True,
        persistent=lambda: True,
    )


def _event_names(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _properties in events]


# --- Done-gate challenge ---


@pytest.mark.asyncio
async def test_done_gate_challenge_emits_goal_challenged(tmp_path: Path) -> None:
    # Prepare: a gated controller and a goal with a completion criterion.
    host = _FakeHost()
    controller = GoalController(host, _store(tmp_path), done_gate=DoneGateMode.VERIFY)
    await controller.run_tool(
        "goal",
        {"objective": "A", "completion_criterion": "done", "verify_command": "true"},
        call_id="c1",
    )

    # Do: the first model-initiated complete is intercepted.
    result = await controller.run_tool("goal", {"status": "complete"}, call_id="c2")

    # Assert: the challenge fired the event, with no user content.
    assert "challenged" in (result.instructions or "").lower()
    assert ("vibe.goal_challenged", {}) in host.events


# --- Machine verification outcome ---


@pytest.mark.asyncio
async def test_verify_passed_emits_goal_verify_passed(tmp_path: Path) -> None:
    # Prepare: a gated controller whose verify command passes in 42ms.
    host = _FakeHost()
    executor = _FakeVerifyExecutor(
        VerifyOutcome(output="ok", ok=True, duration_ms=42, timeout_ms=1000)
    )
    controller = GoalController(
        host, _store(tmp_path), done_gate=DoneGateMode.VERIFY, verify_executor=executor
    )
    await controller.run_tool(
        "goal",
        {"objective": "A", "completion_criterion": "done", "verify_command": "true"},
        call_id="c1",
    )
    await controller.run_tool("goal", {"status": "complete"}, call_id="c2")

    # Do: the confirmed complete runs verification, which passes.
    result = await controller.run_tool(
        "goal", {"status": "complete", "reason": "evidence"}, call_id="c3"
    )

    # Assert: the goal closed and the pass event carries the duration.
    assert result.goal is not None and result.goal.status is GoalStatus.COMPLETE
    assert ("vibe.goal_verify_passed", {"duration_ms": 42}) in host.events
    assert "vibe.goal_verify_failed" not in _event_names(host.events)


@pytest.mark.asyncio
async def test_verify_failed_emits_goal_verify_failed_with_streak(
    tmp_path: Path,
) -> None:
    # Prepare: a gated controller whose verify command fails.
    host = _FakeHost()
    executor = _FakeVerifyExecutor(
        VerifyOutcome(output="nope", ok=False, duration_ms=7, timeout_ms=1000)
    )
    controller = GoalController(
        host, _store(tmp_path), done_gate=DoneGateMode.VERIFY, verify_executor=executor
    )
    await controller.run_tool(
        "goal",
        {"objective": "A", "completion_criterion": "done", "verify_command": "true"},
        call_id="c1",
    )
    await controller.run_tool("goal", {"status": "complete"}, call_id="c2")

    # Do: two confirmed completes, each failing verification.
    from vibe.app_server._goal_state import GoalError

    with pytest.raises(GoalError):
        await controller.run_tool(
            "goal", {"status": "complete", "reason": "evidence"}, call_id="c3"
        )
    await controller.run_tool("goal", {"status": "complete"}, call_id="c4")
    with pytest.raises(GoalError):
        await controller.run_tool(
            "goal", {"status": "complete", "reason": "evidence"}, call_id="c5"
        )

    # Assert: each failure fired the event with its streak and timeout flag.
    assert ("vibe.goal_verify_failed", {"streak": 1, "timed_out": False}) in (
        host.events
    )
    assert ("vibe.goal_verify_failed", {"streak": 2, "timed_out": False}) in (
        host.events
    )
    assert "vibe.goal_verify_passed" not in _event_names(host.events)


# --- Judge error (fail-open) ---


@pytest.mark.asyncio
async def test_judge_error_emits_event_and_completion_stays_fail_open(
    tmp_path: Path,
) -> None:
    # Prepare: a gated controller with a judge that always errors; the goal
    # has a criterion but no verify command, so the judge runs on confirm.
    host = _FakeHost()
    controller = GoalController(
        host, _store(tmp_path), done_gate=DoneGateMode.VERIFY, judge=_FailingJudge()
    )
    await controller.run_tool(
        "goal", {"objective": "A", "completion_criterion": "done"}, call_id="c1"
    )
    await controller.run_tool("goal", {"status": "complete"}, call_id="c2")

    # Do: the confirmed complete runs the erroring judge.
    result = await controller.run_tool(
        "goal", {"status": "complete", "reason": "evidence"}, call_id="c3"
    )

    # Assert: the error event fired and the completion still closed (fail-open).
    assert ("vibe.goal_judge_error", {}) in host.events
    assert result.goal is not None and result.goal.status is GoalStatus.COMPLETE


# --- Auto-unblock spawn ---


@pytest.mark.asyncio
async def test_auto_unblock_spawn_emits_goal_auto_unblock_spawned(
    tmp_path: Path,
) -> None:
    # Prepare: a controller with a queue and auto-unblock enabled (default).
    host = _FakeHost()
    queue = GoalQueueStore(tmp_path / QUEUE_FILENAME, persistent=True)
    controller = GoalController(host, _store(tmp_path), queue=queue)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")

    # Do: the model blocks the goal with a reason and an expectation.
    await controller.run_tool(
        "goal",
        {
            "status": "blocked",
            "reason": "Missing credentials",
            "expectation": "The user provides them",
        },
        call_id="c2",
    )

    # Assert: the investigation spawn fired the event and replaced the goal.
    assert ("vibe.goal_auto_unblock_spawned", {}) in host.events
    goal = controller.goal
    assert goal is not None and goal.kind == "unblock"


# --- Queue promotion ---


@pytest.mark.asyncio
async def test_queue_promotion_emits_goal_queue_promoted(tmp_path: Path) -> None:
    # Prepare: an active goal and two queued successors.
    host = _FakeHost()
    queue = GoalQueueStore(tmp_path / QUEUE_FILENAME, persistent=True)
    controller = GoalController(host, _store(tmp_path), queue=queue)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await queue.append(UpcomingGoalInput(objective="B"), now_ms=1)
    await queue.append(UpcomingGoalInput(objective="C"), now_ms=2)

    # Do: completing the active goal auto-promotes the queue head.
    await controller.run_tool("goal", {"status": "complete"}, call_id="c2")

    # Assert: the event carries the queue depth remaining after the pop.
    assert ("vibe.goal_queue_promoted", {"queue_depth": 1}) in host.events
    promoted = controller.goal
    assert promoted is not None and promoted.objective == "B"


# --- Stall watchdog (through UnifiedSessionGoal's session hooks) ---


@pytest.mark.asyncio
async def test_stall_challenge_emits_goal_stall_detected(tmp_path: Path) -> None:
    # Prepare: an active goal in a session goal with capturing hooks.
    hooks = _FakeHooks()
    goal = _session_goal(tmp_path, hooks)
    await goal.restore()
    await goal.controller.dispatch(
        "goal/set", {"sessionId": _SESSION_ID, "objective": "Fix the parser"}
    )

    # Do: three watchdog turns with an unchanged fingerprint (stall_turns=2).
    await goal.apply_stall_watchdog(git_status="M file.py", stall_turns=2)
    await goal.apply_stall_watchdog(git_status="M file.py", stall_turns=2)
    challenge = await goal.apply_stall_watchdog(git_status="M file.py", stall_turns=2)

    # Assert: the third turn issued the first challenge and fired the event.
    assert challenge is not None
    assert ("vibe.goal_stall_detected", {"challenge": 1}) in hooks.events
    assert "vibe.goal_auto_blocked" not in _event_names(hooks.events)
    # ADR 0008: no event carries the objective text, only counts and ids.
    assert "Fix the parser" not in str(hooks.events)


@pytest.mark.asyncio
async def test_stall_auto_block_emits_goal_auto_blocked(tmp_path: Path) -> None:
    # Prepare: an active goal in a session goal with capturing hooks.
    hooks = _FakeHooks()
    goal = _session_goal(tmp_path, hooks)
    await goal.restore()
    await goal.controller.dispatch(
        "goal/set", {"sessionId": _SESSION_ID, "objective": "Fix the parser"}
    )

    # Do: five watchdog turns with an unchanged fingerprint — the second
    # unanswered challenge auto-blocks the goal.
    challenge: str | None = None
    for _ in range(5):
        challenge = await goal.apply_stall_watchdog(
            git_status="M file.py", stall_turns=2
        )

    # Assert: the auto-block fired its event and blocked the goal as stalled.
    assert challenge is None
    assert ("vibe.goal_stall_detected", {"challenge": 1}) in hooks.events
    assert ("vibe.goal_auto_blocked", {"reason": "stalled"}) in hooks.events
    assert goal.goal is not None
    assert goal.goal.status is GoalStatus.BLOCKED
    assert goal.goal.status_reason is GoalStatusReason.STALLED


# --- Adapter routing to the typed TelemetryClient senders ---


def test_adapter_routes_goal_events_to_their_typed_senders() -> None:
    from vibe.app_server._unified_harness_backend_adapter import _GOAL_TYPED_SENDERS

    # The table covers exactly the eight goal life-cycle events.
    assert set(_GOAL_TYPED_SENDERS) == {
        "vibe.goal_challenged",
        "vibe.goal_verify_passed",
        "vibe.goal_verify_failed",
        "vibe.goal_judge_error",
        "vibe.goal_stall_detected",
        "vibe.goal_auto_blocked",
        "vibe.goal_auto_unblock_spawned",
        "vibe.goal_queue_promoted",
    }

    class _FakeTelemetry:
        def __init__(self) -> None:
            self.sent: list[tuple[str, dict[str, Any]]] = []

        def send_telemetry_event(self, name: str, properties: dict[str, Any]) -> None:
            self.sent.append((name, properties))

    # Each sender's keyword parameters match the event's properties keys, so
    # the payload splats into the typed call and lands on the wire unchanged.
    fake = _FakeTelemetry()
    _GOAL_TYPED_SENDERS["vibe.goal_challenged"](fake)
    _GOAL_TYPED_SENDERS["vibe.goal_verify_passed"](fake, duration_ms=42)
    _GOAL_TYPED_SENDERS["vibe.goal_verify_failed"](fake, streak=2, timed_out=True)
    _GOAL_TYPED_SENDERS["vibe.goal_judge_error"](fake)
    _GOAL_TYPED_SENDERS["vibe.goal_stall_detected"](fake, challenge=1)
    _GOAL_TYPED_SENDERS["vibe.goal_auto_blocked"](fake, reason="stalled")
    _GOAL_TYPED_SENDERS["vibe.goal_auto_unblock_spawned"](fake)
    _GOAL_TYPED_SENDERS["vibe.goal_queue_promoted"](fake, queue_depth=3)

    assert fake.sent == [
        ("vibe.goal_challenged", {}),
        ("vibe.goal_verify_passed", {"duration_ms": 42}),
        ("vibe.goal_verify_failed", {"streak": 2, "timed_out": True}),
        ("vibe.goal_judge_error", {}),
        ("vibe.goal_stall_detected", {"challenge": 1}),
        ("vibe.goal_auto_blocked", {"reason": "stalled"}),
        ("vibe.goal_auto_unblock_spawned", {}),
        ("vibe.goal_queue_promoted", {"queue_depth": 3}),
    ]
