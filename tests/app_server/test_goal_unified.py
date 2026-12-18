"""Tests for the unified goal tool args, action inference, done-gate, and todos."""

from __future__ import annotations

import pytest

from vibe.app_server._goal import GoalToolArgs, infer_goal_action
from vibe.app_server._goal_state import (
    CompleteOutcome,
    GoalError,
    add_goal_todo,
    begin_completion,
    count_incomplete_todos,
    create_goal,
    gate_applies,
    todo_summary_line,
    update_goal_todo,
)
from vibe.app_server._goal_verify import parse_verify_timeout
from vibe.app_server.models import DoneGateMode, GoalTodoItem, PublicGoal


def _goal(**overrides: object) -> PublicGoal:
    goal = create_goal("Test objective", token_budget=None, max_budget=None, now_ms=0)
    return goal.model_copy(update=overrides)


# --- Action inference ---


def test_explicit_action_wins() -> None:
    args = GoalToolArgs(action="get", status="complete")
    assert infer_goal_action(args) == "get"


def test_status_infers_update() -> None:
    assert infer_goal_action(GoalToolArgs(status="complete")) == "update"


def test_objective_infers_create() -> None:
    assert infer_goal_action(GoalToolArgs(objective="Do thing")) == "create"


def test_objectives_list_infers_create() -> None:
    assert infer_goal_action(GoalToolArgs(objectives=["A", "B"])) == "create"


def test_verify_command_infers_update() -> None:
    assert infer_goal_action(GoalToolArgs(verify_command="make test")) == "update"


def test_todo_title_infers_add_todo() -> None:
    assert infer_goal_action(GoalToolArgs(todo_title="Step 1")) == "add_todo"


def test_todo_id_infers_update_todo() -> None:
    assert infer_goal_action(GoalToolArgs(todo_id="t1")) == "update_todo"


def test_goal_id_direction_infers_reorder() -> None:
    args = GoalToolArgs(goal_id="g1", direction="up")
    assert infer_goal_action(args) == "reorder"


def test_goal_id_alone_infers_get() -> None:
    # A bare goal_id must never infer the destructive cancel action.
    assert infer_goal_action(GoalToolArgs(goal_id="g1")) == "get"


def test_goal_id_with_value_infers_set_budget() -> None:
    args = GoalToolArgs(goal_id="g1", value=100, unit="tokens")
    assert infer_goal_action(args) == "set_budget"


def test_value_infers_set_budget() -> None:
    assert infer_goal_action(GoalToolArgs(value=100, unit="tokens")) == "set_budget"


def test_empty_defaults_to_get() -> None:
    assert infer_goal_action(GoalToolArgs()) == "get"


# --- Done-gate ---


def test_gate_applies_to_model_with_criterion() -> None:
    goal = _goal(completion_criterion="Tests pass")
    assert gate_applies(goal, actor="model", done_gate=DoneGateMode.VERIFY)


def test_gate_skips_user_actor() -> None:
    goal = _goal(completion_criterion="Tests pass")
    assert not gate_applies(goal, actor="user", done_gate=DoneGateMode.VERIFY)


def test_gate_skips_when_off() -> None:
    goal = _goal(completion_criterion="Tests pass")
    assert not gate_applies(goal, actor="model", done_gate=DoneGateMode.OFF)


def test_gate_skips_without_criterion() -> None:
    goal = _goal()
    assert not gate_applies(goal, actor="model", done_gate=DoneGateMode.VERIFY)


def test_gate_skips_when_verify_disabled() -> None:
    goal = _goal(completion_criterion="Tests pass", verify_disabled=True)
    assert not gate_applies(goal, actor="model", done_gate=DoneGateMode.VERIFY)


def test_begin_completion_no_goal() -> None:
    decision = begin_completion(
        None,
        actor="model",
        done_gate=DoneGateMode.VERIFY,
        reason=None,
        pending_verification=False,
        verify_failures=0,
        max_verify_failures=3,
    )
    assert decision.outcome == CompleteOutcome.NO_GOAL


def test_begin_completion_ungated_closes() -> None:
    goal = _goal()
    decision = begin_completion(
        goal,
        actor="model",
        done_gate=DoneGateMode.VERIFY,
        reason=None,
        pending_verification=False,
        verify_failures=0,
        max_verify_failures=3,
    )
    assert decision.outcome == CompleteOutcome.CLOSED


def test_begin_completion_verify_mode_challenges_first_call() -> None:
    goal = _goal(completion_criterion="Tests pass")
    decision = begin_completion(
        goal,
        actor="model",
        done_gate=DoneGateMode.VERIFY,
        reason=None,
        pending_verification=False,
        verify_failures=0,
        max_verify_failures=3,
    )
    assert decision.outcome == CompleteOutcome.CHALLENGED
    assert decision.challenge is not None
    assert "Tests pass" in decision.challenge


def test_begin_completion_verify_mode_second_call_needs_reason() -> None:
    goal = _goal(completion_criterion="Tests pass")
    decision = begin_completion(
        goal,
        actor="model",
        done_gate=DoneGateMode.VERIFY,
        reason=None,
        pending_verification=True,
        verify_failures=0,
        max_verify_failures=3,
    )
    assert decision.outcome == CompleteOutcome.VERIFY_FAILED
    assert decision.error is not None
    assert "reason" in str(decision.error)


def test_begin_completion_with_reason_proceeds_to_verification() -> None:
    goal = _goal(completion_criterion="Tests pass", verify_command="make test")
    decision = begin_completion(
        goal,
        actor="model",
        done_gate=DoneGateMode.VERIFY,
        reason="Ran make test, all passed",
        pending_verification=True,
        verify_failures=0,
        max_verify_failures=3,
    )
    assert decision.verify_command == "make test"


def test_begin_completion_evidence_mode_requires_reason() -> None:
    goal = _goal(completion_criterion="Tests pass")
    decision = begin_completion(
        goal,
        actor="model",
        done_gate=DoneGateMode.EVIDENCE,
        reason=None,
        pending_verification=False,
        verify_failures=0,
        max_verify_failures=3,
    )
    assert decision.outcome == CompleteOutcome.VERIFY_FAILED
    assert decision.error is not None


def test_begin_completion_blocks_on_open_todos() -> None:
    goal = _goal(
        completion_criterion="Tests pass",
        todos=[GoalTodoItem(id="t1", title="Fix bug", status="pending")],
    )
    decision = begin_completion(
        goal,
        actor="model",
        done_gate=DoneGateMode.VERIFY,
        reason="Done",
        pending_verification=True,
        verify_failures=0,
        max_verify_failures=3,
    )
    assert decision.error is not None
    assert "todo" in str(decision.error).lower()


# --- Goal todos ---


def test_add_goal_todo_creates_sequential_ids() -> None:
    goal = _goal()
    goal, item1 = add_goal_todo(goal, "First", now_ms=1)
    goal, item2 = add_goal_todo(goal, "Second", now_ms=2)
    assert item1.id == "t1"
    assert item2.id == "t2"
    assert item1.status == "pending"


def test_add_goal_todo_rejects_empty_title() -> None:
    goal = _goal()
    with pytest.raises(GoalError, match="empty"):
        add_goal_todo(goal, "  ", now_ms=1)


def test_update_goal_todo_changes_status() -> None:
    goal = _goal()
    goal, item = add_goal_todo(goal, "Task", now_ms=1)
    goal = update_goal_todo(goal, item.id, "in_progress", now_ms=2)
    assert goal.todos[0].status == "in_progress"
    goal = update_goal_todo(goal, item.id, "done", now_ms=3)
    assert goal.todos[0].status == "done"


def test_update_goal_todo_unknown_id_raises() -> None:
    goal = _goal()
    with pytest.raises(GoalError, match="not found"):
        update_goal_todo(goal, "t99", "done", now_ms=1)


def test_count_incomplete_todos() -> None:
    todos = [
        GoalTodoItem(id="t1", title="A", status="done"),
        GoalTodoItem(id="t2", title="B", status="pending"),
        GoalTodoItem(id="t3", title="C", status="in_progress"),
    ]
    assert count_incomplete_todos(todos) == 2


def test_todo_summary_line_renders_markers() -> None:
    todos = [
        GoalTodoItem(id="t1", title="Done task", status="done"),
        GoalTodoItem(id="t2", title="Active task", status="in_progress"),
        GoalTodoItem(id="t3", title="Pending task", status="pending"),
    ]
    line = todo_summary_line(todos)
    assert "Todo (1/3 done):" in line
    assert "[x] Done task (t1)" in line
    assert "[~] Active task (t2)" in line
    assert "[ ] Pending task (t3)" in line


def test_todo_summary_line_empty() -> None:
    assert todo_summary_line([]) == ""


# --- Verify timeout parsing ---


def test_parse_verify_timeout_minutes() -> None:
    assert parse_verify_timeout("20m") == 1_200_000


def test_parse_verify_timeout_hours() -> None:
    assert parse_verify_timeout("1h") == 3_600_000


def test_parse_verify_timeout_seconds() -> None:
    assert parse_verify_timeout("30s") == 30_000


def test_parse_verify_timeout_bare_seconds() -> None:
    assert parse_verify_timeout("90") == 90_000


def test_parse_verify_timeout_rejects_zero() -> None:
    with pytest.raises(ValueError, match="positive"):
        parse_verify_timeout("0s")


def test_parse_verify_timeout_rejects_over_max() -> None:
    with pytest.raises(ValueError, match="exceed"):
        parse_verify_timeout("2h")


def test_parse_verify_timeout_rejects_invalid() -> None:
    with pytest.raises(ValueError):
        parse_verify_timeout("abc")
