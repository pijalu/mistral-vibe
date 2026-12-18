from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.app_server._goal import (
    GoalChange,
    GoalController,
    GoalToolQueueItem,
    GoalToolResult,
)
from vibe.app_server._goal_cost import GoalSpend, ModelSpend
from vibe.app_server._goal_state import GoalError
from vibe.app_server._goal_store import GoalTurn, UnifiedGoalStore
from vibe.app_server._goal_verify import VerifyCommandExecutor, VerifyOutcome
from vibe.app_server._session_backend_port import SessionBackendError
from vibe.app_server.models import (
    DoneGateMode,
    GoalBudget,
    GoalCost,
    GoalModelCost,
    GoalStatus,
    GoalStatusReason,
)
from vibe.app_server.protocol import (
    GoalClearResponse,
    GoalGetResponse,
    GoalQueueAppendResponse,
    GoalQueueClearResponse,
    GoalQueueListResponse,
    GoalQueueRemoveResponse,
    GoalQueueReorderResponse,
    GoalQueueUpdateResponse,
    GoalSetResponse,
    ProtocolErrorCode,
)

_SESSION_ID = "session-1"


@dataclass
class FakeGoalHost:
    available: bool = True
    max_budget: int | None = None
    priced: bool = True
    changes: list[GoalChange] = field(default_factory=list)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def require_session(self, session_id: str) -> None:
        if session_id != _SESSION_ID:
            raise SessionBackendError(ProtocolErrorCode.NOT_FOUND, session_id)

    def goals_available(self) -> bool:
        return self.available

    def max_token_budget(self) -> int | None:
        return self.max_budget

    def cost_budget_available(self) -> bool:
        return self.priced

    def goal_changed(self, change: GoalChange) -> None:
        self.changes.append(change)

    def record_goal_event(self, name: str, properties: dict[str, Any]) -> None:
        self.events.append((name, properties))


def _queue_of(result: GoalToolResult) -> list[GoalToolQueueItem]:
    """The result's queue; these tests exercise actions that carry it."""
    assert result.queue is not None
    return result.queue


def _controller(
    tmp_path: Path, host: FakeGoalHost | None = None
) -> tuple[GoalController, FakeGoalHost, UnifiedGoalStore]:
    host = host or FakeGoalHost()
    store = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: True)
    return GoalController(host, store), host, store


async def _set(controller: GoalController, **params: Any) -> GoalSetResponse:
    result = await controller.dispatch("goal/set", {"sessionId": _SESSION_ID, **params})
    assert isinstance(result.response, GoalSetResponse)
    return result.response


@pytest.mark.asyncio
async def test_a_set_goal_is_persisted_before_the_response(tmp_path: Path) -> None:
    # Prepare
    controller, host, _store = _controller(tmp_path)

    # Do
    response = await _set(controller, objective="Make CI green", tokenBudget=1000)

    # Assert
    stored = json.loads((tmp_path / "goal.json").read_text())
    assert stored["goal"]["goalId"] == response.goal.goal_id
    assert stored["goal"]["tokenBudget"] == 1000
    assert [change.action for change in host.changes] == ["set"]


@pytest.mark.asyncio
async def test_a_restored_store_returns_the_same_goal(tmp_path: Path) -> None:
    # Prepare
    controller, _host, _store = _controller(tmp_path)
    created = await _set(controller, objective="Make CI green")
    restored = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: True)

    # Do
    await restored.restore()

    # Assert
    assert restored.goal == created.goal


@pytest.mark.asyncio
async def test_a_retried_set_returns_the_recorded_answer(tmp_path: Path) -> None:
    # Prepare
    controller, host, _store = _controller(tmp_path)
    first = await _set(controller, objective="First", idempotencyKey="k-1")

    # Do
    retried = await _set(controller, objective="First", idempotencyKey="k-1")

    # Assert
    assert retried == first
    assert len(host.changes) == 1


@pytest.mark.asyncio
async def test_omitting_the_budget_keeps_it_and_null_removes_it(tmp_path: Path) -> None:
    # Prepare
    controller, _host, _store = _controller(tmp_path)
    await _set(controller, objective="Goal", tokenBudget=1000)

    # Do
    kept = await _set(controller, objective="Goal, refined")
    removed = await _set(controller, tokenBudget=None)

    # Assert
    assert kept.goal.token_budget == 1000
    assert removed.goal.token_budget is None


@pytest.mark.asyncio
async def test_omitting_the_cost_budget_keeps_it_and_null_removes_it(
    tmp_path: Path,
) -> None:
    # Prepare
    controller, _host, _store = _controller(tmp_path)
    created = await _set(controller, objective="Goal", costBudgetUsd=1.5)

    # Do
    kept = await _set(controller, tokenBudget=1000)
    removed = await _set(controller, costBudgetUsd=None)

    # Assert
    assert created.goal.cost_budget_usd == 1.5
    assert kept.goal.cost_budget_usd == 1.5
    assert removed.goal.cost_budget_usd is None
    assert "costBudgetUsd" not in removed.goal.model_dump(mode="json", by_alias=True)


@pytest.mark.asyncio
async def test_a_cost_budget_shows_the_unpriced_usage_it_does_not_count(
    tmp_path: Path,
) -> None:
    # Prepare
    controller, _host, store = _controller(tmp_path)
    await _set(controller, objective="Goal")
    unpriced = GoalSpend(models={"glm": ModelSpend(model="GLM", unpriced_tokens=500)})
    await store.update(
        lambda goal, accounting: (
            goal,
            accounting.model_copy(update={"spend": unpriced}),
        )
    )

    # Do
    budgeted = await _set(controller, costBudgetUsd=1.0)
    removed = await _set(controller, costBudgetUsd=None)

    # Assert
    assert budgeted.goal.cost is not None
    assert budgeted.goal.cost.is_partial
    assert budgeted.goal.cost.amount_usd == 0
    assert removed.goal.cost is None


@pytest.mark.asyncio
async def test_the_goal_tools_give_the_model_the_cost_as_one_amount(
    tmp_path: Path,
) -> None:
    # Prepare
    controller, _host, store = _controller(tmp_path)
    await _set(controller, objective="Goal", costBudgetUsd=1.0)
    cost = GoalCost(
        amount_usd=0.42,
        is_partial=True,
        models=[GoalModelCost(model="GLM 5.3", amount_usd=None)],
    )
    # Stopped by its cost budget, so ``reached_budget`` is set and only the
    # tool view's own exclusion keeps it from the model.
    await store.update(
        lambda goal, accounting: (
            None
            if goal is None
            else goal.model_copy(
                update={
                    "cost": cost,
                    "status": GoalStatus.BUDGET_LIMITED,
                    "reached_budget": GoalBudget.COST,
                }
            ),
            accounting,
        )
    )
    assert store.goal is not None
    assert store.goal.reached_budget is GoalBudget.COST

    # Do
    result = await controller.run_tool("get_goal", {}, call_id="call-1")

    # Assert
    goal = result.model_dump(mode="json")["goal"]
    assert goal["costUsd"] == 0.42
    assert goal["costBudgetUsd"] == 1.0
    assert "cost" not in goal
    assert "reachedBudget" not in goal


@pytest.mark.asyncio
async def test_a_cost_budget_is_refused_while_the_model_has_no_prices(
    tmp_path: Path,
) -> None:
    # Prepare
    controller, host, store = _controller(tmp_path, FakeGoalHost(priced=False))

    # Do / Assert
    with pytest.raises(SessionBackendError, match="no configured prices") as error:
        await _set(controller, objective="Goal", costBudgetUsd=1.0)
    assert error.value.code is ProtocolErrorCode.INVALID_PARAMS
    assert store.goal is None
    assert host.changes == []


@pytest.mark.asyncio
async def test_a_retried_cost_budget_set_answers_after_a_switch_to_an_unpriced_model(
    tmp_path: Path,
) -> None:
    # Prepare
    controller, host, _store = _controller(tmp_path)
    first = await _set(
        controller, objective="Goal", costBudgetUsd=1.0, idempotencyKey="set-1"
    )
    host.priced = False

    # Do
    retried = await _set(
        controller, objective="Goal", costBudgetUsd=1.0, idempotencyKey="set-1"
    )

    # Assert
    assert retried == first


@pytest.mark.asyncio
async def test_resending_a_budget_keeps_a_goal_its_running_turn_stopped(
    tmp_path: Path,
) -> None:
    # Prepare
    controller, _host, store = _controller(tmp_path)
    created = await _set(controller, objective="Goal", tokenBudget=1000)
    goal_id = created.goal.goal_id
    await store.update(
        lambda goal, accounting: (
            None
            if goal is None
            else goal.model_copy(
                update={
                    "status": GoalStatus.BUDGET_LIMITED,
                    "reached_budget": GoalBudget.TOKEN,
                }
            ),
            accounting.model_copy(
                update={
                    "turns": {
                        "t-1": GoalTurn(
                            goal_id=goal_id, objective_revision=1, tokens=1200
                        )
                    }
                }
            ),
        )
    )

    # Do
    resent = await _set(controller, tokenBudget=1000)

    # Assert
    assert resent.goal.status is GoalStatus.BUDGET_LIMITED
    assert store.goal is not None
    assert store.goal.tokens_used == 0


@pytest.mark.asyncio
async def test_a_cost_budget_can_be_removed_while_the_model_has_no_prices(
    tmp_path: Path,
) -> None:
    # Prepare
    controller, host, _store = _controller(tmp_path)
    await _set(controller, objective="Goal", costBudgetUsd=1.0)
    host.priced = False

    # Do
    removed = await _set(controller, costBudgetUsd=None)

    # Assert
    assert removed.goal.cost_budget_usd is None


@pytest.mark.asyncio
async def test_a_stale_edit_is_a_conflict(tmp_path: Path) -> None:
    # Prepare
    controller, _host, _store = _controller(tmp_path)
    created = await _set(controller, objective="Goal")
    await _set(controller, objective="Goal, edited elsewhere")

    # Do / Assert
    with pytest.raises(SessionBackendError) as error:
        await _set(controller, status="paused", expectedRevision=created.goal.revision)
    assert error.value.code is ProtocolErrorCode.CONFLICT


@pytest.mark.asyncio
async def test_clear_removes_the_goal_file(tmp_path: Path) -> None:
    # Prepare
    controller, host, _store = _controller(tmp_path)
    created = await _set(controller, objective="Goal")

    # Do
    result = await controller.dispatch(
        "goal/clear", {"sessionId": _SESSION_ID, "expectedGoalId": created.goal.goal_id}
    )
    read = await controller.dispatch("goal/get", {"sessionId": _SESSION_ID})

    # Assert
    assert result.response == GoalClearResponse(cleared=True)
    assert read.response == GoalGetResponse(goal=None)
    assert not (tmp_path / "goal.json").exists()
    assert [change.action for change in host.changes] == ["set", "clear"]


@pytest.mark.asyncio
async def test_goals_are_unavailable_in_a_headless_session(tmp_path: Path) -> None:
    # Prepare
    controller, _host, _store = _controller(tmp_path, FakeGoalHost(available=False))

    # Do / Assert
    with pytest.raises(SessionBackendError) as error:
        await _set(controller, objective="Goal")
    assert error.value.code is ProtocolErrorCode.NOT_IMPLEMENTED


@pytest.mark.asyncio
async def test_the_model_cannot_replace_an_unfinished_goal(tmp_path: Path) -> None:
    # Prepare
    controller, _host, _store = _controller(tmp_path)
    await _set(controller, objective="The user's goal")

    # Do / Assert
    with pytest.raises(GoalError, match="Only the user") as error:
        await controller.run_tool(
            "create_goal", {"objective": "Another"}, call_id="call-1"
        )
    # Every client replaces a goal its own way: the model asks for the
    # action, not for the CLI's /goal command.
    assert "ask them to replace the goal" in str(error.value)
    assert "/goal" not in str(error.value)


@pytest.mark.asyncio
async def test_a_model_created_goal_takes_the_configured_default_turn_budget(
    tmp_path: Path,
) -> None:
    # Prepare
    host = FakeGoalHost()
    store = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: False)
    controller = GoalController(host, store, default_turn_budget=50)

    # Do
    await controller.run_tool("create_goal", {"objective": "Ship it"}, call_id="call-1")

    # Assert
    assert store.goal is not None
    assert store.goal.turn_budget == 50


@pytest.mark.asyncio
async def test_a_user_set_goal_takes_the_configured_default_turn_budget(
    tmp_path: Path,
) -> None:
    # Prepare
    host = FakeGoalHost()
    store = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: False)
    controller = GoalController(host, store, default_turn_budget=50)

    # Do
    response = await _set(controller, objective="Ship it")

    # Assert
    assert response.goal is not None
    assert response.goal.turn_budget == 50


@pytest.mark.asyncio
async def test_completing_asks_the_model_for_a_final_report(tmp_path: Path) -> None:
    # Prepare
    controller, host, _store = _controller(tmp_path)
    await _set(controller, objective="Goal")

    # Do
    result = await controller.run_tool(
        "update_goal", {"status": "complete"}, call_id="call-1"
    )

    # Assert
    assert result.goal is not None
    assert result.goal.status is GoalStatus.COMPLETE
    assert result.goal.status_reason is GoalStatusReason.MODEL
    assert result.instructions is not None
    assert host.changes[-1].source == "model"


@pytest.mark.asyncio
async def test_a_replayed_tool_call_does_not_apply_twice(tmp_path: Path) -> None:
    # Prepare
    controller, host, _store = _controller(tmp_path)
    await _set(controller, objective="Goal")
    first = await controller.run_tool(
        "update_goal", {"status": "complete"}, call_id="call-1"
    )

    # Do
    replayed = await controller.run_tool(
        "update_goal", {"status": "complete"}, call_id="call-1"
    )

    # Assert
    assert replayed == first
    assert len(host.changes) == 2


@pytest.mark.asyncio
async def test_a_corrupt_goal_file_fails_restore(tmp_path: Path) -> None:
    # Prepare
    (tmp_path / "goal.json").write_text("{not json")
    store = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: True)

    # Do / Assert
    with pytest.raises(Exception, match="Failed to read the goal"):
        await store.restore()
    quarantined = await store.quarantine_corrupt_store()
    assert quarantined.exists()
    assert store.goal is None


# --- Queue RPCs (U-011) ---


def _controller_with_queue(
    tmp_path: Path,
) -> tuple[GoalController, FakeGoalHost, UnifiedGoalStore]:
    from vibe.app_server._goal_queue import QUEUE_FILENAME, GoalQueueStore

    host = FakeGoalHost()
    store = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: True)
    queue = GoalQueueStore(tmp_path / QUEUE_FILENAME, persistent=True)
    controller = GoalController(host, store, queue=queue)
    return controller, host, store


@pytest.mark.asyncio
async def test_queue_list_returns_empty_when_no_queue(tmp_path: Path) -> None:
    """*Prepare*: A controller without a queue. *Do*: goal/queue/list.
    *Assert*: Empty list returned.
    """
    controller, _host, _store = _controller(tmp_path)
    result = await controller.dispatch("goal/queue/list", {"sessionId": _SESSION_ID})
    assert isinstance(result.response, GoalQueueListResponse)
    assert result.response.goals == []
    assert result.response.active_goal is None


@pytest.mark.asyncio
async def test_queue_append_adds_goal(tmp_path: Path) -> None:
    """*Prepare*: A controller with a queue. *Do*: goal/queue/append.
    *Assert*: Goal appears in the queue.
    """
    controller, _host, _store = _controller_with_queue(tmp_path)
    result = await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Fix the parser"}
    )
    assert isinstance(result.response, GoalQueueAppendResponse)
    assert len(result.response.goals) == 1
    assert result.response.goals[0].objective == "Fix the parser"


@pytest.mark.asyncio
async def test_queue_append_with_prepend_adds_to_front(tmp_path: Path) -> None:
    """*Prepare*: A controller with a queue. *Do*: Append two goals, second with prepend.
    *Assert*: Prepended goal is first.
    """
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "First"}
    )
    result = await controller.dispatch(
        "goal/queue/append",
        {"sessionId": _SESSION_ID, "objective": "Second", "prepend": True},
    )
    assert isinstance(result.response, GoalQueueAppendResponse)
    assert len(result.response.goals) == 2
    assert result.response.goals[0].objective == "Second"
    assert result.response.goals[1].objective == "First"


@pytest.mark.asyncio
async def test_queue_list_returns_queued_goals(tmp_path: Path) -> None:
    """*Prepare*: A controller with two queued goals. *Do*: goal/queue/list.
    *Assert*: Both goals returned.
    """
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task A"}
    )
    await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task B"}
    )
    result = await controller.dispatch("goal/queue/list", {"sessionId": _SESSION_ID})
    assert isinstance(result.response, GoalQueueListResponse)
    assert len(result.response.goals) == 2


@pytest.mark.asyncio
async def test_queue_update_edits_a_queued_goal(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    appended = await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task A"}
    )
    assert isinstance(appended.response, GoalQueueAppendResponse)
    goal_id = appended.response.goals[0].id

    result = await controller.dispatch(
        "goal/queue/update",
        {
            "sessionId": _SESSION_ID,
            "goalId": goal_id,
            "objective": "Task A revised",
            "tokenBudget": 1000,
            "handover": "note",
        },
    )
    assert isinstance(result.response, GoalQueueUpdateResponse)
    assert result.response.updated is not None
    assert result.response.updated.id == goal_id
    assert result.response.updated.objective == "Task A revised"
    assert result.response.updated.token_budget == 1000
    assert result.response.updated.handover == "note"


@pytest.mark.asyncio
async def test_queue_update_absent_fields_keep_their_values(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    appended = await controller.dispatch(
        "goal/queue/append",
        {"sessionId": _SESSION_ID, "objective": "Task A", "handover": "keep"},
    )
    assert isinstance(appended.response, GoalQueueAppendResponse)
    goal_id = appended.response.goals[0].id

    result = await controller.dispatch(
        "goal/queue/update",
        {"sessionId": _SESSION_ID, "goalId": goal_id, "objective": "Task B"},
    )
    assert isinstance(result.response, GoalQueueUpdateResponse)
    assert result.response.updated is not None
    assert result.response.updated.objective == "Task B"
    assert result.response.updated.handover == "keep"


@pytest.mark.asyncio
async def test_queue_update_explicit_null_clears_a_field(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    appended = await controller.dispatch(
        "goal/queue/append",
        {"sessionId": _SESSION_ID, "objective": "Task A", "handover": "clear"},
    )
    assert isinstance(appended.response, GoalQueueAppendResponse)
    goal_id = appended.response.goals[0].id

    result = await controller.dispatch(
        "goal/queue/update",
        {"sessionId": _SESSION_ID, "goalId": goal_id, "handover": None},
    )
    assert isinstance(result.response, GoalQueueUpdateResponse)
    assert result.response.updated is not None
    assert result.response.updated.handover is None


@pytest.mark.asyncio
async def test_queue_update_unknown_id_is_a_noop(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task A"}
    )

    result = await controller.dispatch(
        "goal/queue/update",
        {"sessionId": _SESSION_ID, "goalId": "nope", "objective": "Task B"},
    )
    assert isinstance(result.response, GoalQueueUpdateResponse)
    assert result.response.updated is None
    assert len(result.response.goals) == 1
    assert result.response.goals[0].objective == "Task A"


@pytest.mark.asyncio
async def test_queue_update_rejects_an_empty_objective(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    appended = await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task A"}
    )
    assert isinstance(appended.response, GoalQueueAppendResponse)
    goal_id = appended.response.goals[0].id

    with pytest.raises(SessionBackendError):
        await controller.dispatch(
            "goal/queue/update",
            {"sessionId": _SESSION_ID, "goalId": goal_id, "objective": "  "},
        )


@pytest.mark.asyncio
async def test_queue_remove_removes_goal(tmp_path: Path) -> None:
    """*Prepare*: A controller with a queued goal. *Do*: goal/queue/remove.
    *Assert*: Goal is removed and returned.
    """
    controller, _host, _store = _controller_with_queue(tmp_path)
    append = await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task A"}
    )
    assert isinstance(append.response, GoalQueueAppendResponse)
    goal_id = append.response.goals[0].id

    result = await controller.dispatch(
        "goal/queue/remove", {"sessionId": _SESSION_ID, "goalId": goal_id}
    )
    assert isinstance(result.response, GoalQueueRemoveResponse)
    assert result.response.goals == []
    assert result.response.removed is not None
    assert result.response.removed.id == goal_id


@pytest.mark.asyncio
async def test_queue_reorder_moves_goal(tmp_path: Path) -> None:
    """*Prepare*: A controller with two queued goals. *Do*: goal/queue/reorder down.
    *Assert*: Order is swapped.
    """
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "First"}
    )
    append = await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Second"}
    )
    assert isinstance(append.response, GoalQueueAppendResponse)
    first_id = append.response.goals[0].id

    result = await controller.dispatch(
        "goal/queue/reorder",
        {"sessionId": _SESSION_ID, "goalId": first_id, "direction": "down"},
    )
    assert isinstance(result.response, GoalQueueReorderResponse)
    assert result.response.goals[0].objective == "Second"
    assert result.response.goals[1].objective == "First"


@pytest.mark.asyncio
async def test_queue_clear_removes_all(tmp_path: Path) -> None:
    """*Prepare*: A controller with two queued goals. *Do*: goal/queue/clear.
    *Assert*: All goals cleared and returned.
    """
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task A"}
    )
    await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task B"}
    )

    result = await controller.dispatch("goal/queue/clear", {"sessionId": _SESSION_ID})
    assert isinstance(result.response, GoalQueueClearResponse)
    assert len(result.response.cleared) == 2

    # Verify the queue is now empty.
    listed = await controller.dispatch("goal/queue/list", {"sessionId": _SESSION_ID})
    assert isinstance(listed.response, GoalQueueListResponse)
    assert listed.response.goals == []


@pytest.mark.asyncio
async def test_set_pause_after_complete_via_goal_set(tmp_path: Path) -> None:
    """*Prepare*: A controller with an active goal. *Do*: goal/set with
    pauseAfterComplete. *Assert*: The flag is set on the goal.
    """
    controller, _host, _store = _controller(tmp_path)
    await _set(controller, objective="Make CI green")

    response = await _set(controller, pauseAfterComplete=True)
    assert response.goal.pause_after_complete is True

    response = await _set(controller, pauseAfterComplete=False)
    assert response.goal.pause_after_complete is False


@pytest.mark.asyncio
async def test_verify_without_goal_raises(tmp_path: Path) -> None:
    """*Prepare*: A controller with no goal. *Do*: goal/verify.
    *Assert*: Raises GoalError.
    """
    controller, _host, _store = _controller(tmp_path)

    with pytest.raises(Exception, match="No goal"):
        await controller.dispatch(
            "goal/verify", {"sessionId": _SESSION_ID, "expectedGoalId": "goal-1"}
        )


@pytest.mark.asyncio
async def test_verify_without_command_raises(tmp_path: Path) -> None:
    """*Prepare*: A controller with a goal that has no verify command.
    *Do*: goal/verify. *Assert*: Raises GoalError.
    """
    controller, _host, _store = _controller(tmp_path)
    response = await _set(controller, objective="Make CI green")

    with pytest.raises(Exception, match="no verify command"):
        await controller.dispatch(
            "goal/verify",
            {"sessionId": _SESSION_ID, "expectedGoalId": response.goal.goal_id},
        )


@pytest.mark.asyncio
async def test_verify_with_wrong_goal_id_raises(tmp_path: Path) -> None:
    """*Prepare*: A controller with a goal. *Do*: goal/verify with a stale
    goal ID. *Assert*: Raises conflict.
    """
    controller, _host, _store = _controller(tmp_path)
    await _set(controller, objective="Make CI green")

    with pytest.raises(Exception, match="replaced"):
        await controller.dispatch(
            "goal/verify", {"sessionId": _SESSION_ID, "expectedGoalId": "stale-goal-id"}
        )


@pytest.mark.asyncio
async def test_set_verify_disabled_via_goal_set(tmp_path: Path) -> None:
    """*Prepare*: A controller with an active goal. *Do*: goal/set with
    verifyDisabled. *Assert*: The flag is set on the goal.
    """
    controller, _host, _store = _controller(tmp_path)
    await _set(controller, objective="Make CI green")

    response = await _set(controller, verifyDisabled=True)
    assert response.goal.verify_disabled is True

    response = await _set(controller, verifyDisabled=False)
    assert response.goal.verify_disabled is False


# --- Unified `goal` tool dispatcher ---


@pytest.mark.asyncio
async def test_batch_create_activates_the_first_and_queues_the_rest(
    tmp_path: Path,
) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)

    result = await controller.run_tool(
        "goal", {"objectives": ["A", "B", "C"]}, call_id="call-batch"
    )

    assert store.goal is not None and store.goal.objective == "A"
    listed = await controller.dispatch("goal/queue/list", {"sessionId": _SESSION_ID})
    assert isinstance(listed.response, GoalQueueListResponse)
    assert [g.objective for g in listed.response.goals] == ["B", "C"]
    assert "2 goal(s) waiting" in (result.instructions or "")


@pytest.mark.asyncio
async def test_batch_create_with_an_unfinished_goal_queues_every_objective(
    tmp_path: Path,
) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    await controller.run_tool("goal", {"objectives": ["B", "C"]}, call_id="call-batch")

    assert store.goal is not None and store.goal.objective == "A"
    listed = await controller.dispatch("goal/queue/list", {"sessionId": _SESSION_ID})
    assert isinstance(listed.response, GoalQueueListResponse)
    assert [g.objective for g in listed.response.goals] == ["B", "C"]


@pytest.mark.asyncio
async def test_single_create_with_an_unfinished_goal_still_fails_closed(
    tmp_path: Path,
) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool("goal", {"objective": "B"}, call_id="call-b")
    assert excinfo.value.kind == "conflict"


@pytest.mark.asyncio
async def test_set_budget_maps_units_to_goal_fields(tmp_path: Path) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    await controller.run_tool(
        "goal", {"value": 500, "unit": "tokens"}, call_id="call-tokens"
    )
    assert store.goal is not None and store.goal.token_budget == 500

    await controller.run_tool(
        "goal", {"value": 1.5, "unit": "hours"}, call_id="call-hours"
    )
    assert store.goal is not None and store.goal.wall_clock_budget_ms == 5_400_000

    await controller.run_tool(
        "goal", {"value": 3, "unit": "turns"}, call_id="call-turns"
    )
    assert store.goal is not None and store.goal.turn_budget == 3


@pytest.mark.asyncio
async def test_set_budget_without_a_value_clears_the_field(tmp_path: Path) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")
    await controller.run_tool(
        "goal", {"value": 500, "unit": "tokens"}, call_id="call-tokens"
    )

    await controller.run_tool("goal", {"unit": "tokens"}, call_id="call-clear")

    assert store.goal is not None and store.goal.token_budget is None


@pytest.mark.asyncio
async def test_set_budget_rejects_a_fractional_token_budget(tmp_path: Path) -> None:
    controller, _host, _store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal", {"value": 100.5, "unit": "tokens"}, call_id="call-bad"
        )
    assert excinfo.value.kind == "invalid"


@pytest.mark.asyncio
async def test_update_resume_restarts_a_paused_goal(tmp_path: Path) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")
    await controller.run_tool(
        "goal", {"status": "paused", "reason": "waiting"}, call_id="call-pause"
    )
    assert store.goal is not None and store.goal.status is GoalStatus.PAUSED

    await controller.run_tool("goal", {"status": "active"}, call_id="call-resume")

    assert store.goal is not None and store.goal.status is GoalStatus.ACTIVE


@pytest.mark.asyncio
async def test_update_resume_restarts_a_blocked_goal(tmp_path: Path) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")
    await controller.run_tool(
        "goal",
        {"status": "blocked", "reason": "no access", "expectation": "grant access"},
        call_id="call-block",
    )
    assert store.goal is not None and store.goal.status is GoalStatus.BLOCKED

    await controller.run_tool("goal", {"status": "active"}, call_id="call-resume")

    assert store.goal is not None and store.goal.status is GoalStatus.ACTIVE


@pytest.mark.asyncio
async def test_update_resume_rejects_an_already_active_goal(tmp_path: Path) -> None:
    controller, _host, _store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool("goal", {"status": "active"}, call_id="call-resume")
    assert "already active" in str(excinfo.value)


@pytest.mark.asyncio
async def test_verify_command_edit_fails_closed(tmp_path: Path) -> None:
    controller, _host, _store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal", {"verify_command": "make test"}, call_id="call-verify"
        )
    assert "dangerous mutation" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_bare_goal_id_gets_the_goal_instead_of_cancelling(
    tmp_path: Path,
) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")
    assert store.goal is not None

    await controller.run_tool(
        "goal", {"goal_id": store.goal.goal_id}, call_id="call-get"
    )
    assert store.goal is not None and store.goal.objective == "A"
    assert store.goal.status is GoalStatus.ACTIVE

    with pytest.raises(GoalError, match="No active goal with id"):
        await controller.run_tool(
            "goal", {"goal_id": "whatever"}, call_id="call-get-mismatch"
        )
    assert store.goal is not None and store.goal.status is GoalStatus.ACTIVE


@pytest.mark.asyncio
async def test_update_with_mismatched_goal_id_fails_loudly(tmp_path: Path) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal",
            {"status": "paused", "reason": "r", "goal_id": "whatever"},
            call_id="call-update",
        )
    assert excinfo.value.kind == "conflict"
    assert "does not match the active goal" in str(excinfo.value)
    assert store.goal is not None and store.goal.status is GoalStatus.ACTIVE

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "update_goal",
            {"status": "paused", "reason": "r", "goal_id": "whatever"},
            call_id="call-update-standalone",
        )
    assert excinfo.value.kind == "conflict"


@pytest.mark.asyncio
async def test_update_with_matching_goal_id_succeeds(tmp_path: Path) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")
    assert store.goal is not None

    await controller.run_tool(
        "goal",
        {"status": "paused", "reason": "r", "goal_id": store.goal.goal_id},
        call_id="call-update",
    )
    assert store.goal is not None and store.goal.status is GoalStatus.PAUSED


@pytest.mark.asyncio
async def test_complete_with_mismatched_goal_id_fails_loudly(tmp_path: Path) -> None:
    controller, _host, store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="call-a")

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal",
            {"status": "complete", "reason": "r", "goal_id": "whatever"},
            call_id="call-complete",
        )
    assert excinfo.value.kind == "conflict"
    assert store.goal is not None and store.goal.status is GoalStatus.ACTIVE


class _FakeVerifyExecutor(VerifyCommandExecutor):
    """Canned verify outcome, optionally running an async hook first."""

    def __init__(
        self,
        outcome: VerifyOutcome,
        on_verify: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(default_timeout_ms=1000)
        self._outcome = outcome
        self._on_verify = on_verify

    async def verify(
        self, command: str, *, timeout_ms: int = 0, cwd: str | None = None
    ) -> VerifyOutcome:
        if self._on_verify is not None:
            await self._on_verify()
        return self._outcome


def _gated_controller(
    tmp_path: Path, executor: VerifyCommandExecutor, *, max_verify_failures: int = 3
) -> tuple[GoalController, FakeGoalHost, UnifiedGoalStore]:
    host = FakeGoalHost()
    store = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: True)
    controller = GoalController(
        host,
        store,
        done_gate=DoneGateMode.VERIFY,
        verify_executor=executor,
        max_verify_failures=max_verify_failures,
    )
    return controller, host, store


@pytest.mark.asyncio
async def test_close_rejects_when_the_goal_changed_during_verification(
    tmp_path: Path,
) -> None:
    store = UnifiedGoalStore(tmp_path / "goal.json", persistent=lambda: True)
    host = FakeGoalHost()
    controller: GoalController | None = None

    async def edit_during_verify() -> None:
        assert controller is not None
        await controller.dispatch(
            "goal/set", {"sessionId": _SESSION_ID, "objective": "A edited"}
        )

    controller = GoalController(
        host,
        store,
        done_gate=DoneGateMode.VERIFY,
        verify_executor=_FakeVerifyExecutor(
            VerifyOutcome(output="ok", ok=True, duration_ms=1, timeout_ms=1000),
            on_verify=edit_during_verify,
        ),
    )
    await controller.run_tool(
        "goal",
        {"objective": "A", "completion_criterion": "done", "verify_command": "true"},
        call_id="c1",
    )
    challenged = await controller.run_tool("goal", {"status": "complete"}, call_id="c2")
    assert "challenged" in (challenged.instructions or "").lower()

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal", {"status": "complete", "reason": "evidence"}, call_id="c3"
        )

    assert excinfo.value.kind == "conflict"
    assert store.goal is not None and store.goal.status is GoalStatus.ACTIVE


@pytest.mark.asyncio
async def test_postpone_preserves_all_goal_fields(tmp_path: Path) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool(
        "goal",
        {
            "objective": "A",
            "token_budget": 500,
            "completion_criterion": "done",
            "verify_command": "true",
        },
        call_id="c1",
    )
    await _set(controller, verifyDisabled=True, pauseAfterComplete=True)
    before = store.goal
    assert before is not None

    await controller.run_tool("goal", {"action": "postpone"}, call_id="c2")

    after = store.goal
    assert after is not None
    assert after.goal_id == before.goal_id
    assert after.objective == "A"
    assert after.token_budget == 500
    assert after.completion_criterion == "done"
    assert after.verify_command == "true"
    assert after.verify_disabled is True
    assert after.pause_after_complete is True


@pytest.mark.asyncio
async def test_list_shows_the_queue_with_ids(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await controller.run_tool(
        "goal", {"objectives": ["B", "C"], "handover": "note-b"}, call_id="c2"
    )

    result = await controller.run_tool("goal", {"action": "list"}, call_id="c3")

    assert [item.objective for item in _queue_of(result)] == ["B", "C"]
    assert all(item.goal_id for item in _queue_of(result))
    assert _queue_of(result)[0].handover == "note-b"
    assert _queue_of(result)[1].handover is None
    assert "goal_id" in (result.instructions or "")


@pytest.mark.asyncio
async def test_list_without_a_queue_configured_carries_no_queue(tmp_path: Path) -> None:
    controller, _host, _store = _controller(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")

    result = await controller.run_tool("goal", {"action": "list"}, call_id="c2")

    assert result.queue is None


@pytest.mark.asyncio
async def test_get_with_a_queued_id_fails_with_a_clear_message(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    created = await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")
    queued_id = _queue_of(created)[0].goal_id

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal", {"action": "get", "goal_id": queued_id}, call_id="c3"
        )

    assert excinfo.value.kind == "invalid"
    assert queued_id in str(excinfo.value)
    assert "list" in str(excinfo.value)


@pytest.mark.asyncio
async def test_reorder_with_an_unknown_id_fails_loudly(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    created = await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")
    before = [item.goal_id for item in _queue_of(created)]

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal",
            {"action": "reorder", "goal_id": "goal-nope", "direction": "up"},
            call_id="c3",
        )

    assert excinfo.value.kind == "invalid"
    after = await controller.run_tool("goal", {"action": "list"}, call_id="c4")
    assert [item.goal_id for item in _queue_of(after)] == before


@pytest.mark.asyncio
async def test_reorder_by_model_moves_a_queued_goal(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    created = await controller.run_tool(
        "goal", {"objectives": ["B", "C"]}, call_id="c2"
    )
    first, second = (item.goal_id for item in _queue_of(created))

    result = await controller.run_tool(
        "goal",
        {"action": "reorder", "goal_id": second, "direction": "up"},
        call_id="c3",
    )

    assert [item.goal_id for item in _queue_of(result)] == [second, first]


@pytest.mark.asyncio
async def test_promote_with_an_unknown_id_fails_before_touching_anything(
    tmp_path: Path,
) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    created = await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")
    active_before = store.goal
    assert active_before is not None
    queue_before = [item.goal_id for item in _queue_of(created)]

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal", {"action": "promote", "goal_id": "goal-nope"}, call_id="c3"
        )

    assert excinfo.value.kind == "invalid"
    assert store.goal is not None
    assert store.goal.goal_id == active_before.goal_id
    assert store.goal.status is active_before.status
    after = await controller.run_tool("goal", {"action": "list"}, call_id="c4")
    assert [item.goal_id for item in _queue_of(after)] == queue_before


@pytest.mark.asyncio
async def test_promote_by_model_activates_the_requested_goal(tmp_path: Path) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    created = await controller.run_tool(
        "goal", {"objectives": ["B", "C"]}, call_id="c2"
    )
    goal_b, goal_c = (item.goal_id for item in _queue_of(created))
    active_a = store.goal
    assert active_a is not None

    result = await controller.run_tool(
        "goal", {"action": "promote", "goal_id": goal_c}, call_id="c3"
    )

    promoted = store.goal
    assert promoted is not None
    assert promoted.goal_id == goal_c
    assert promoted.objective == "C"
    assert promoted.status is GoalStatus.ACTIVE
    assert [item.goal_id for item in _queue_of(result)] == [active_a.goal_id, goal_b]


def test_the_tool_result_parses_the_older_shape_without_a_queue() -> None:
    result = GoalToolResult.model_validate({
        "goal": None,
        "instructions": "Queue is empty.",
    })

    assert result.queue is None


@pytest.mark.asyncio
async def test_a_mutation_result_does_not_claim_an_empty_queue(tmp_path: Path) -> None:
    """A result that does not carry the queue says null, never a false []."""
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")

    paused = await controller.run_tool(
        "goal",
        {"action": "update", "status": "paused", "reason": "testing"},
        call_id="c3",
    )

    assert paused.queue is None
    listed = await controller.run_tool("goal", {"action": "list"}, call_id="c4")
    assert [item.objective for item in (listed.queue or [])] == ["B"]


@pytest.mark.asyncio
async def test_completion_promotes_the_successor_with_its_queued_id(
    tmp_path: Path,
) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")

    listed = await controller.dispatch("goal/queue/list", {"sessionId": _SESSION_ID})
    assert isinstance(listed.response, GoalQueueListResponse)
    queued_id = listed.response.goals[0].id

    await controller.run_tool("goal", {"status": "complete"}, call_id="c3")

    promoted = store.goal
    assert promoted is not None and promoted.objective == "B"
    assert promoted.goal_id == queued_id


@pytest.mark.asyncio
async def test_pause_after_complete_promotes_the_successor_paused(
    tmp_path: Path,
) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await _set(controller, pauseAfterComplete=True)
    await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")

    await controller.run_tool("goal", {"status": "complete"}, call_id="c3")

    promoted = store.goal
    assert promoted is not None and promoted.objective == "B"
    assert promoted.status is GoalStatus.PAUSED
    assert promoted.status_reason is GoalStatusReason.USER


@pytest.mark.asyncio
async def test_user_clear_promotes_the_queue_head_paused(tmp_path: Path) -> None:
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")
    goal_a = store.goal
    assert goal_a is not None

    await controller.dispatch(
        "goal/clear", {"sessionId": _SESSION_ID, "expectedGoalId": goal_a.goal_id}
    )

    promoted = store.goal
    assert promoted is not None and promoted.objective == "B"
    assert promoted.status is GoalStatus.PAUSED


@pytest.mark.asyncio
async def test_completion_promotes_with_evidence_handover_and_model_source(
    tmp_path: Path,
) -> None:
    controller, host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await controller.run_tool("goal", {"objectives": ["B"]}, call_id="c2")

    await controller.run_tool(
        "goal", {"status": "complete", "reason": "pytest green"}, call_id="c3"
    )

    promoted = store.goal
    assert promoted is not None and promoted.objective == "B"
    assert promoted.handover == "pytest green"
    assert host.changes[-1].source == "model"
    assert host.changes[-1].action == "promoted"


@pytest.mark.asyncio
async def test_completion_combines_evidence_with_the_queued_handover(
    tmp_path: Path,
) -> None:
    """*Prepare*: A goal A, and B queued with its own handover note.
    *Do*: Complete A with evidence.
    *Assert*: B's handover carries both, labeled — neither suppresses the
    other.
    """
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await controller.dispatch(
        "goal/queue/append",
        {
            "sessionId": _SESSION_ID,
            "objective": "B",
            "handover": "check the parser first",
        },
    )

    await controller.run_tool(
        "goal", {"status": "complete", "reason": "pytest green"}, call_id="c2"
    )

    promoted = store.goal
    assert promoted is not None and promoted.objective == "B"
    assert promoted.handover is not None
    assert "Completion evidence from the previous goal:\npytest green" in (
        promoted.handover
    )
    assert "Note queued with this goal:\ncheck the parser first" in promoted.handover


@pytest.mark.asyncio
async def test_create_honors_handover_and_fresh_context(tmp_path: Path) -> None:
    """The model's create stores the handover and fresh context it passes."""
    controller, _host, store = _controller_with_queue(tmp_path)
    await controller.run_tool(
        "goal",
        {"objective": "A", "handover": "note from predecessor", "fresh_context": True},
        call_id="c1",
    )
    goal = store.goal
    assert goal is not None
    assert goal.handover == "note from predecessor"
    assert goal.fresh_context is True


@pytest.mark.asyncio
async def test_batch_queue_carries_create_fields_on_the_first_only(
    tmp_path: Path,
) -> None:
    """Queued objectives get fresh_context and handover on the first only."""
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    await controller.run_tool(
        "goal",
        {"objectives": ["B", "C"], "fresh_context": True, "handover": "queued note"},
        call_id="c2",
    )
    result = await controller.dispatch("goal/queue/list", {"sessionId": _SESSION_ID})
    assert isinstance(result.response, GoalQueueListResponse)
    queued = result.response.goals
    assert [g.objective for g in queued] == ["B", "C"]
    assert queued[0].fresh_context is True
    assert queued[0].handover == "queued note"
    assert queued[1].fresh_context is False
    assert queued[1].handover is None


@pytest.mark.asyncio
async def test_non_create_actions_reject_handover_and_fresh_context(
    tmp_path: Path,
) -> None:
    """Params an action ignores fail loud instead of being silently dropped."""
    controller, _host, _store = _controller_with_queue(tmp_path)
    await controller.run_tool("goal", {"objective": "A"}, call_id="c1")
    for params in (
        {"status": "paused", "handover": "x"},
        {"status": "paused", "fresh_context": True},
        {"action": "set_budget", "value": 100, "unit": "tokens", "handover": "x"},
    ):
        with pytest.raises(GoalError, match="create fields"):
            await controller.run_tool("goal", params, call_id="c2")


@pytest.mark.asyncio
async def test_queue_update_accepts_fresh_context(tmp_path: Path) -> None:
    controller, _host, _store = _controller_with_queue(tmp_path)
    appended = await controller.dispatch(
        "goal/queue/append", {"sessionId": _SESSION_ID, "objective": "Task A"}
    )
    assert isinstance(appended.response, GoalQueueAppendResponse)
    goal_id = appended.response.goals[0].id

    result = await controller.dispatch(
        "goal/queue/update",
        {"sessionId": _SESSION_ID, "goalId": goal_id, "freshContext": True},
    )
    assert isinstance(result.response, GoalQueueUpdateResponse)
    assert result.response.updated is not None
    assert result.response.updated.fresh_context is True

    cleared = await controller.dispatch(
        "goal/queue/update",
        {"sessionId": _SESSION_ID, "goalId": goal_id, "freshContext": None},
    )
    assert isinstance(cleared.response, GoalQueueUpdateResponse)
    assert cleared.response.updated is not None
    assert cleared.response.updated.fresh_context is False


@pytest.mark.asyncio
async def test_user_set_accepts_fresh_context(tmp_path: Path) -> None:
    controller, _host, _store = _controller(tmp_path)
    created = await _set(controller, objective="A", freshContext=True)
    assert created.goal.fresh_context is True
    edited = await _set(controller, objective="A edited", freshContext=False)
    assert edited.goal.fresh_context is False


@pytest.mark.asyncio
async def test_verify_failure_escalates_at_the_configured_max(tmp_path: Path) -> None:
    controller, _host, store = _gated_controller(
        tmp_path,
        _FakeVerifyExecutor(
            VerifyOutcome(output="boom", ok=False, duration_ms=1, timeout_ms=1000)
        ),
        max_verify_failures=1,
    )
    await controller.run_tool(
        "goal",
        {"objective": "A", "completion_criterion": "done", "verify_command": "false"},
        call_id="c1",
    )
    await controller.run_tool("goal", {"status": "complete"}, call_id="c2")

    with pytest.raises(GoalError) as excinfo:
        await controller.run_tool(
            "goal", {"status": "complete", "reason": "x"}, call_id="c3"
        )

    assert "Stop retrying" in str(excinfo.value)
    goal_id = store.goal.goal_id if store.goal else ""
    assert controller._verify_failures.get(goal_id) == 1


@pytest.mark.asyncio
async def test_verify_streak_resets_on_user_status_change(tmp_path: Path) -> None:
    controller, _host, store = _gated_controller(
        tmp_path,
        _FakeVerifyExecutor(
            VerifyOutcome(output="boom", ok=False, duration_ms=1, timeout_ms=1000)
        ),
    )
    await controller.run_tool(
        "goal",
        {"objective": "A", "completion_criterion": "done", "verify_command": "false"},
        call_id="c1",
    )
    await controller.run_tool("goal", {"status": "complete"}, call_id="c2")
    with pytest.raises(GoalError):
        await controller.run_tool(
            "goal", {"status": "complete", "reason": "x"}, call_id="c3"
        )
    goal_id = store.goal.goal_id if store.goal else ""
    assert controller._verify_failures.get(goal_id) == 1

    await _set(controller, status="paused")

    assert controller._verify_failures == {}
    assert controller._pending_verification == {}
