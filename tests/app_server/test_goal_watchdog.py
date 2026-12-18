"""Tests for stall watchdog, auto-unblock, and mutation confirmation."""

from __future__ import annotations

from vibe.app_server._goal_state import create_goal
from vibe.app_server._goal_watchdog import (
    MAX_CONSECUTIVE_UNBLOCK_SPAWNS,
    USER_ONLY_OPERATIONS,
    build_block_handoff,
    build_unblock_objective,
    check_stall,
    compute_progress_fingerprint,
    confirmation_unavailable_error,
    requires_confirmation,
    should_spawn_unblock,
)
from vibe.app_server.models import GoalTodoItem, PublicGoal


def _goal(**overrides: object) -> PublicGoal:
    goal = create_goal("Test objective", token_budget=None, max_budget=None, now_ms=0)
    return goal.model_copy(update=overrides)


# --- Stall watchdog ---


def test_fingerprint_changes_with_todos() -> None:
    goal = _goal(todos=[GoalTodoItem(id="t1", title="A", status="pending")])
    fp1 = compute_progress_fingerprint(goal, "")
    goal2 = _goal(todos=[GoalTodoItem(id="t1", title="A", status="done")])
    fp2 = compute_progress_fingerprint(goal2, "")
    assert fp1 != fp2


def test_fingerprint_changes_with_git_status() -> None:
    goal = _goal()
    fp1 = compute_progress_fingerprint(goal, "M file.py")
    fp2 = compute_progress_fingerprint(goal, "M other.py")
    assert fp1 != fp2


def test_fingerprint_stable_for_same_state() -> None:
    goal = _goal()
    assert compute_progress_fingerprint(goal, "") == compute_progress_fingerprint(
        goal, ""
    )


def test_stall_disabled_when_zero() -> None:
    result, fp, streak, count = check_stall("abc", "abc", 5, 0, 0)
    assert not result.challenged
    assert not result.auto_blocked


def test_stall_no_challenge_below_threshold() -> None:
    result, _fp, streak, _count = check_stall("abc", "abc", 0, 0, 5)
    assert not result.challenged
    assert streak == 1


def test_stall_challenge_at_threshold() -> None:
    result, _fp, _streak, count = check_stall("abc", "abc", 4, 0, 5)
    assert result.challenged
    assert result.challenge_text is not None
    assert count == 1


def test_stall_auto_block_after_two_challenges() -> None:
    result, _fp, _streak, _count = check_stall("abc", "abc", 4, 1, 5)
    assert result.auto_blocked


def test_stall_resets_on_fingerprint_change() -> None:
    result, _fp, streak, count = check_stall("def", "abc", 4, 1, 5)
    assert not result.challenged
    assert streak == 0
    assert count == 0


# --- Auto-unblock ---


def test_unblock_objective_contains_blocker() -> None:
    obj = build_unblock_objective("Fix bug", "Tests failing", "Fix the tests")
    assert "Fix bug" in obj
    assert "Tests failing" in obj
    assert "Fix the tests" in obj


def test_block_handoff_format() -> None:
    handoff = build_block_handoff("API down", "API restored")
    assert "API down" in handoff
    assert "API restored" in handoff


def test_should_spawn_unblock_justified_block() -> None:
    assert should_spawn_unblock(
        kind="",
        auto_unblock_enabled=True,
        queue_available=True,
        spawn_count=0,
        has_reason=True,
        has_expectation=True,
    )


def test_should_spawn_unblock_terminal_investigation() -> None:
    assert not should_spawn_unblock(
        kind="unblock",
        auto_unblock_enabled=True,
        queue_available=True,
        spawn_count=0,
        has_reason=True,
        has_expectation=True,
    )


def test_should_spawn_unblock_spawn_cap() -> None:
    assert not should_spawn_unblock(
        kind="",
        auto_unblock_enabled=True,
        queue_available=True,
        spawn_count=MAX_CONSECUTIVE_UNBLOCK_SPAWNS,
        has_reason=True,
        has_expectation=True,
    )


def test_should_spawn_unblock_requires_justification() -> None:
    assert not should_spawn_unblock(
        kind="",
        auto_unblock_enabled=True,
        queue_available=True,
        spawn_count=0,
        has_reason=True,
        has_expectation=False,
    )


def test_should_spawn_unblock_disabled() -> None:
    assert not should_spawn_unblock(
        kind="",
        auto_unblock_enabled=False,
        queue_available=True,
        spawn_count=0,
        has_reason=True,
        has_expectation=True,
    )


def test_should_spawn_unblock_no_queue() -> None:
    assert not should_spawn_unblock(
        kind="",
        auto_unblock_enabled=True,
        queue_available=False,
        spawn_count=0,
        has_reason=True,
        has_expectation=True,
    )


# --- Mutation confirmation ---


def test_user_only_operations() -> None:
    assert requires_confirmation("cancel")
    assert requires_confirmation("replace")
    assert requires_confirmation("disable_verify")
    assert not requires_confirmation("create")
    assert not requires_confirmation("get")
    assert not requires_confirmation("add_todo")


def test_confirmation_unavailable_error() -> None:
    error = confirmation_unavailable_error("cancel")
    assert "cancel" in str(error)
    assert "no interactive user" in str(error)


def test_all_user_only_operations_have_confirmation() -> None:
    for op in USER_ONLY_OPERATIONS:
        assert requires_confirmation(op)


# --- apply_stall_check (engine integration) ---


def test_apply_stall_check_no_stall() -> None:
    from vibe.app_server._goal_engine import apply_stall_check
    from vibe.app_server._goal_store import GoalAccounting

    goal = _goal()
    accounting = GoalAccounting()
    updated_goal, updated_accounting, challenge = apply_stall_check(
        goal, accounting, git_status="", stall_turns=5
    )
    assert updated_goal.status == goal.status
    assert challenge is None
    assert updated_accounting.stall_streak == 0


def test_apply_stall_check_challenge_after_threshold() -> None:
    from vibe.app_server._goal_engine import apply_stall_check
    from vibe.app_server._goal_store import GoalAccounting

    goal = _goal()
    accounting = GoalAccounting()
    # First call establishes the fingerprint baseline.
    goal, accounting, _ = apply_stall_check(
        goal, accounting, git_status="", stall_turns=5
    )
    # Now set up near-threshold state with the correct fingerprint.
    accounting = accounting.model_copy(update={"stall_streak": 4})
    # Next call with same fingerprint hits the threshold.
    goal, accounting, challenge = apply_stall_check(
        goal, accounting, git_status="", stall_turns=5
    )
    assert challenge is not None
    assert "progress" in challenge.lower()


def test_apply_stall_check_auto_blocks() -> None:
    from vibe.app_server._goal_engine import apply_stall_check
    from vibe.app_server._goal_store import GoalAccounting
    from vibe.app_server.models import GoalStatus, GoalStatusReason

    goal = _goal()
    accounting = GoalAccounting()
    # Establish fingerprint baseline.
    goal, accounting, _ = apply_stall_check(
        goal, accounting, git_status="", stall_turns=5
    )
    # Set up: streak at threshold-1, already challenged once.
    accounting = accounting.model_copy(
        update={"stall_streak": 4, "stall_challenge_count": 1}
    )
    # Next call hits threshold → second challenge → auto-block.
    goal, accounting, _ = apply_stall_check(
        goal, accounting, git_status="", stall_turns=5
    )
    assert goal.status == GoalStatus.BLOCKED
    assert goal.status_reason == GoalStatusReason.STALLED


# --- Friendly names ---


def test_generate_friendly_name_format() -> None:
    from vibe.app_server._goal_state import generate_friendly_name

    name = generate_friendly_name(set())
    assert "." in name
    parts = name.split(".")
    assert len(parts) == 2


def test_generate_friendly_name_avoids_collisions() -> None:
    from vibe.app_server._goal_state import generate_friendly_name

    name1 = generate_friendly_name(set())
    name2 = generate_friendly_name({name1})
    assert name1 != name2


def test_generate_friendly_name_fallback() -> None:
    # Fill all combos.
    import itertools

    from vibe.app_server._goal_state import (
        _FRIENDLY_ADJECTIVES,
        _FRIENDLY_NOUNS,
        generate_friendly_name,
    )

    all_names = {
        f"{a}.{n}" for a, n in itertools.product(_FRIENDLY_ADJECTIVES, _FRIENDLY_NOUNS)
    }
    name = generate_friendly_name(all_names)
    assert name.startswith("happy.fox.")


# --- Mutation confirmation wiring ---


def test_cancel_requires_confirmation() -> None:
    from vibe.app_server._goal_watchdog import (
        confirmation_unavailable_error,
        requires_confirmation,
    )

    assert requires_confirmation("cancel")
    error = confirmation_unavailable_error("cancel")
    assert "cancel" in str(error)
    assert "user" in str(error).lower()


def test_should_spawn_unblock_integration() -> None:
    from vibe.app_server._goal_watchdog import should_spawn_unblock

    # Standard goal, justified block, queue available, under cap → spawn.
    assert should_spawn_unblock(
        kind="",
        auto_unblock_enabled=True,
        queue_available=True,
        spawn_count=0,
        has_reason=True,
        has_expectation=True,
    )
    # Investigation goal → never spawn (terminal).
    assert not should_spawn_unblock(
        kind="unblock",
        auto_unblock_enabled=True,
        queue_available=True,
        spawn_count=0,
        has_reason=True,
        has_expectation=True,
    )
    # At cap → no spawn.
    assert not should_spawn_unblock(
        kind="",
        auto_unblock_enabled=True,
        queue_available=True,
        spawn_count=2,
        has_reason=True,
        has_expectation=True,
    )
