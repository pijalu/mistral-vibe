"""Stall watchdog, auto-unblock, and mutation confirmation (ADR 0025, 0026).

Pure functions, free of I/O. The stall watchdog fingerprints progress (todos +
git status) and auto-blocks after unanswered challenges. Auto-unblock spawns an
investigation goal when a goal blocks with justification. Mutation confirmation
defines which operations require explicit user authorization.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib

from vibe.app_server._goal_state import GoalError
from vibe.app_server.models import PublicGoal

__all__ = [
    "MAX_CONSECUTIVE_UNBLOCK_SPAWNS",
    "UNBLOCK_COMPLETION_CRITERION",
    "USER_ONLY_OPERATIONS",
    "StallResult",
    "build_block_handoff",
    "build_unblock_objective",
    "check_stall",
    "compute_progress_fingerprint",
    "confirmation_unavailable_error",
    "requires_confirmation",
    "should_spawn_unblock",
]


# --- Stall watchdog (P6) ---


def compute_progress_fingerprint(goal: PublicGoal, git_status: str) -> str:
    """Hash of todo IDs+statuses and git status; detects lack of progress.

    Outside a git repository the git half degrades to a constant, leaving a
    todos-only fingerprint.
    """
    parts = [f"{t.id}:{t.status}" for t in goal.todos]
    parts.append(f"git:{git_status.strip()}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class StallResult:
    """The stall watchdog's decision for one continuation turn."""

    challenged: bool = False
    auto_blocked: bool = False
    challenge_text: str | None = None
    streak: int = 0


def check_stall(
    fingerprint: str,
    previous_fingerprint: str | None,
    streak: int,
    challenge_count: int,
    stall_turns: int,
) -> tuple[StallResult, str, int, int]:
    """Evaluate the stall watchdog for one turn.

    Returns (result, new_fingerprint, new_streak, new_challenge_count).
    An unchanged fingerprint for `stall_turns` consecutive turns injects a
    challenge; 2 unanswered challenges auto-block the goal.
    """
    if stall_turns <= 0:
        return StallResult(), fingerprint, 0, 0

    if fingerprint == previous_fingerprint:
        new_streak = streak + 1
    else:
        return StallResult(streak=0), fingerprint, 0, 0

    if new_streak >= stall_turns:
        new_challenge_count = challenge_count + 1
        if new_challenge_count >= MAX_UNANSWERED_STALL_CHALLENGES:
            return (
                StallResult(auto_blocked=True, streak=new_streak),
                fingerprint,
                0,
                0,
            )
        return (
            StallResult(
                challenged=True,
                challenge_text=(
                    "No measurable progress detected. Make concrete progress, "
                    "revise your todos, or block the goal with reason + expectation."
                ),
                streak=new_streak,
            ),
            fingerprint,
            0,
            new_challenge_count,
        )

    return StallResult(streak=new_streak), fingerprint, new_streak, challenge_count


# --- Auto-unblock (P6) ---

MAX_CONSECUTIVE_UNBLOCK_SPAWNS = 2
MAX_UNANSWERED_STALL_CHALLENGES = 2

UNBLOCK_COMPLETION_CRITERION = (
    "The concrete solution found is stated in the completion reason, including "
    "the exact change to make, so the queued goal that resumes next can execute "
    "it — OR the investigation proved no autonomous solution exists and the goal "
    "was blocked with reason + expectation instead."
)


def build_unblock_objective(
    blocked_objective: str, reason: str, expectation: str
) -> str:
    """Objective for an auto-spawned unblocking investigation goal."""
    return (
        f"Unblocking investigation for: {blocked_objective[:1200]}\n\n"
        f"The goal blocked with reason: {reason[:700]}\n"
        f"Unblock condition: {expectation[:700]}\n\n"
        "Investigate the blocker and either:\n"
        "1. Create an execution goal (priority: front) implementing the solution, "
        "then complete citing it, OR\n"
        "2. Block yourself with reason + expectation to ask the user.\n"
        "Do NOT create a duplicate goal for the same work — the blocked goal is "
        "already queued at the front."
    )


def build_block_handoff(reason: str, expectation: str) -> str:
    """Handoff note carried by the re-queued blocked goal."""
    return (
        f"Blocked with reason: {reason[:700]}\nUnblock condition: {expectation[:700]}"
    )


def should_spawn_unblock(
    *,
    kind: str,
    auto_unblock_enabled: bool,
    queue_available: bool,
    spawn_count: int,
    has_reason: bool,
    has_expectation: bool,
) -> bool:
    """Whether a justified block should spawn an unblocking investigation.

    Investigations (kind="unblock") are terminal: they never spawn successors.
    At most MAX_CONSECUTIVE_UNBLOCK_SPAWNS consecutive spawns are allowed.
    """
    if not auto_unblock_enabled or not queue_available:
        return False
    if kind == "unblock":
        return False
    if spawn_count >= MAX_CONSECUTIVE_UNBLOCK_SPAWNS:
        return False
    return has_reason and has_expectation


# --- Mutation confirmation (P7) ---

# Operations that remove or weaken the proof of work. These require explicit
# user confirmation; with no interactive user they fail closed.
USER_ONLY_OPERATIONS = frozenset({
    "cancel",
    "replace",
    "clear_queue",
    "disable_verify",
    "rescope_verify",
    "drop_criterion",
    "drop_todo",
})


def requires_confirmation(operation: str) -> bool:
    """Whether a goal operation requires explicit user confirmation."""
    return operation in USER_ONLY_OPERATIONS


def confirmation_unavailable_error(operation: str) -> GoalError:
    """The fail-closed error when no interactive user is available."""
    return GoalError(
        "invalid",
        f"Operation {operation!r} requires user confirmation, but no interactive "
        "user is available. Report this to the user — do not retry. The user can "
        "perform this operation directly.",
    )
