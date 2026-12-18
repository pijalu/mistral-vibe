"""The durable goal's state machine, free of I/O.

Every user and model mutation is a pure function from the current goal to the
next one, so the store only persists what these functions return and the rules
can be tested without a session.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
import math
import secrets
from typing import Literal

from vibe.app_server.models import (
    DoneGateMode,
    GoalBudget,
    GoalStatus,
    GoalStatusReason,
    GoalTodoItem,
    PublicGoal,
    VerifyFailure,
)

__all__ = [
    "KEEP_BUDGET",
    "MAX_OBJECTIVE_CHARS",
    "CompleteOutcome",
    "CompletionDecision",
    "GoalError",
    "GoalSetRequest",
    "ModelGoalStatus",
    "add_goal_todo",
    "apply_model_status",
    "apply_user_set",
    "begin_completion",
    "budget_name",
    "budget_reached",
    "count_incomplete_todos",
    "create_goal",
    "gate_applies",
    "generate_friendly_name",
    "is_unfinished",
    "normalize_objective",
    "reached_budget",
    "replace_goal_todos",
    "set_pause_after_complete",
    "should_promote_paused",
    "todo_summary_line",
    "update_goal_todo",
    "validate_budget",
    "validate_cost_budget",
]

MAX_OBJECTIVE_CHARS = 4000

type ModelGoalStatus = Literal["active", "complete", "blocked", "paused"]
type ErrorKind = Literal["invalid", "conflict"]


class _KeepBudget:
    """Marks a ``goal/set`` that leaves the token budget as it is."""


KEEP_BUDGET = _KeepBudget()


class GoalError(ValueError):
    """A rejected goal mutation. ``kind`` picks the protocol error code."""

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind


# --- Done-gate (ADR 0026) ---


class CompleteOutcome:
    """How a completion request ended."""

    CLOSED = "closed"
    CHALLENGED = "challenged"
    VERIFY_FAILED = "verify_failed"
    NO_GOAL = "no_goal"


@dataclass(frozen=True, slots=True)
class CompletionDecision:
    """The fast, locked verdict of ``begin_completion``."""

    outcome: str
    goal: PublicGoal | None = None
    challenge: str | None = None
    verify_command: str | None = None
    verify_timeout_ms: int = 0
    failure: VerifyFailure | None = None
    error: GoalError | None = None


def gate_applies(goal: PublicGoal, *, actor: str, done_gate: DoneGateMode) -> bool:
    """Whether the done-gate guards this completion.

    Only model-initiated completions of unmanaged goals with a recorded
    criterion are gated. User and runtime completions bypass the gate.
    """
    return (
        done_gate is not DoneGateMode.OFF
        and actor == "model"
        and goal.managed_by == ""
        and goal.completion_criterion is not None
        and not goal.verify_disabled
    )


def count_incomplete_todos(todos: list[GoalTodoItem]) -> int:
    """How many goal todos are not yet done."""
    return sum(1 for t in todos if t.status != "done")


# --- Friendly names (P5) ---

_FRIENDLY_ADJECTIVES = (
    "happy",
    "swift",
    "brave",
    "calm",
    "bold",
    "keen",
    "warm",
    "bright",
    "gentle",
    "lively",
    "proud",
    "quiet",
    "sharp",
    "smooth",
    "steady",
    "wild",
)
_FRIENDLY_NOUNS = (
    "fox",
    "river",
    "stone",
    "bird",
    "leaf",
    "cloud",
    "star",
    "wave",
    "pine",
    "reef",
    "moon",
    "wind",
    "fall",
    "lake",
    "hill",
    "fern",
)


def generate_friendly_name(used_names: set[str]) -> str:
    """Generate a collision-free friendly alias like "happy.fox".

    Uses a deterministic combo of adjective+noun; falls back to appending a
    number when all combos are taken.
    """
    import itertools

    for adj, noun in itertools.product(_FRIENDLY_ADJECTIVES, _FRIENDLY_NOUNS):
        name = f"{adj}.{noun}"
        if name not in used_names:
            return name
    # All 256 combos taken: append a counter.
    counter = 2
    while f"happy.fox.{counter}" in used_names:
        counter += 1
    return f"happy.fox.{counter}"


# --- Pause-after-complete (P5) ---


def set_pause_after_complete(
    goal: PublicGoal, armed: bool, *, now_ms: int
) -> PublicGoal:
    """Arm or disarm the pause-after-complete one-shot flag.

    When armed, the queued successor promotes PAUSED on completion instead of
    auto-starting, so the user can review the completion evidence first.
    The flag is durable and dies with the goal.
    """
    return goal.model_copy(
        update={
            "pause_after_complete": armed,
            "revision": goal.revision + 1,
            "updated_at": now_ms,
        }
    )


def should_promote_paused(goal: PublicGoal) -> bool:
    """Whether the queue successor should promote PAUSED (not auto-start).

    True when the completing goal had pause-after-complete armed, or when the
    goal is being cancelled (not completed) — cancellation never auto-starts.
    """
    return goal.pause_after_complete


def begin_completion(
    goal: PublicGoal | None,
    *,
    actor: str,
    done_gate: DoneGateMode,
    reason: str | None,
    pending_verification: bool,
    verify_failures: int,
    max_verify_failures: int,
) -> CompletionDecision:
    """The fast, locked part of a completion request.

    Returns a decision: close immediately, challenge, require verification, or
    fail. The caller runs machine verification unlocked, then calls
    ``finish_completion`` or ``fail_completion``.
    """
    if goal is None or goal.status is not GoalStatus.ACTIVE:
        return CompletionDecision(outcome=CompleteOutcome.NO_GOAL)

    if not gate_applies(goal, actor=actor, done_gate=done_gate):
        return CompletionDecision(outcome=CompleteOutcome.CLOSED, goal=goal)

    # Todo consistency: open todos block gated completion.
    incomplete = count_incomplete_todos(goal.todos)
    if incomplete > 0:
        titles = [t.title for t in goal.todos if t.status != "done"]
        return CompletionDecision(
            outcome=CompleteOutcome.VERIFY_FAILED,
            goal=goal,
            error=GoalError(
                "invalid",
                f"{incomplete} todo(s) still open: {', '.join(titles)}. "
                "Mark them done or update them before completing.",
            ),
        )

    # Verify mode: first complete is challenged.
    if done_gate is DoneGateMode.VERIFY and not pending_verification:
        # ADR 0029: user-provided text inside <untrusted_*> tags is HTML-escaped,
        # same as the per-turn reminder fields and _goal.py's goal notes.
        criterion = escape(goal.completion_criterion or "", quote=False)
        challenge = (
            "Completion challenged. Audit the completion criterion below, then "
            'call update_goal with status "complete" again and a reason citing '
            "concrete evidence (commands run, tests passing, files changed).\n\n"
            f"<untrusted_completion_criterion>\n{criterion}\n"
            "</untrusted_completion_criterion>"
        )
        return CompletionDecision(
            outcome=CompleteOutcome.CHALLENGED, goal=goal, challenge=challenge
        )

    # Evidence mode and verify-confirmed both require a reason.
    if reason is None or not reason.strip():
        message = (
            "Completion requires a reason citing the validation evidence: "
            "commands run, outputs observed, tests passing."
        )
        if max_verify_failures > 0 and verify_failures >= max_verify_failures:
            # ADR 0026: failures escalate messaging but never auto-block.
            message += (
                f"\n\nVerification has failed {verify_failures} times in a row. "
                "Stop retrying this completion: fix the underlying failure, or "
                "ask the user to re-scope the criterion or verify command."
            )
        return CompletionDecision(
            outcome=CompleteOutcome.VERIFY_FAILED,
            goal=goal,
            error=GoalError("invalid", message),
        )

    # Machine verification required.
    return CompletionDecision(
        outcome=CompleteOutcome.VERIFY_FAILED,  # sentinel: verification needed
        goal=goal,
        verify_command=goal.verify_command,
        verify_timeout_ms=goal.verify_timeout_ms or 0,
    )


# --- Goal-linked todos (ADR 0028) ---


def _next_todo_id(todos: list[GoalTodoItem]) -> str:
    """Lowest unused numeric ID as a string; IDs are never reused."""
    used = {t.id for t in todos}
    i = 1
    while f"t{i}" in used:
        i += 1
    return f"t{i}"


def add_goal_todo(
    goal: PublicGoal, title: str, *, now_ms: int
) -> tuple[PublicGoal, GoalTodoItem]:
    """Append a todo to the goal's linked list. Returns updated goal + new item."""
    title = title.strip()
    if not title:
        raise GoalError("invalid", "Todo title cannot be empty.")
    item = GoalTodoItem(id=_next_todo_id(goal.todos), title=title, status="pending")
    updated = goal.model_copy(
        update={
            "todos": [*goal.todos, item],
            "revision": goal.revision + 1,
            "updated_at": now_ms,
        }
    )
    return updated, item


def update_goal_todo(
    goal: PublicGoal, todo_id: str, status: str, *, now_ms: int
) -> PublicGoal:
    """Set a goal todo's status (pending | in_progress | done)."""
    match status:
        case "pending" | "in_progress" | "done":
            normalized = status
        case _:
            raise GoalError(
                "invalid",
                f"Unknown todo status {status!r}: expected 'pending', "
                "'in_progress', or 'done'.",
            )
    found = False
    todos: list[GoalTodoItem] = []
    for t in goal.todos:
        if t.id == todo_id:
            todos.append(t.model_copy(update={"status": normalized}))
            found = True
        else:
            todos.append(t)
    if not found:
        raise GoalError("invalid", f"Todo {todo_id!r} not found.")
    return goal.model_copy(
        update={"todos": todos, "revision": goal.revision + 1, "updated_at": now_ms}
    )


def replace_goal_todos(
    goal: PublicGoal, todos: list[GoalTodoItem], *, now_ms: int
) -> PublicGoal:
    """Replace the goal's whole todo list, bumping revision and updated_at.

    The todo tool writes the full list in one call, where add_goal_todo and
    update_goal_todo change a single item.
    """
    return goal.model_copy(
        update={"todos": todos, "revision": goal.revision + 1, "updated_at": now_ms}
    )


def todo_summary_line(todos: list[GoalTodoItem]) -> str:
    """Render the todo list as a compact summary. Empty string when no todos."""
    if not todos:
        return ""
    done = sum(1 for t in todos if t.status == "done")
    lines = [f"Todo ({done}/{len(todos)} done):"]
    for item in todos:
        mark = {"done": "[x]", "in_progress": "[~]"}.get(item.status, "[ ]")
        lines.append(f"  {mark} {item.title} ({item.id})")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class GoalSetRequest:
    """A user ``goal/set``; ``None`` fields leave the goal as it is."""

    objective: str | None = None
    status: Literal["active", "paused"] | None = None
    token_budget: int | None | _KeepBudget = KEEP_BUDGET
    cost_budget_usd: float | None | _KeepBudget = KEEP_BUDGET
    replace: bool = False
    expected_goal_id: str | None = None
    expected_revision: int | None = None
    pause_after_complete: bool | None = None
    verify_disabled: bool | None = None
    fresh_context: bool | None = None


def normalize_objective(objective: str) -> str:
    text = objective.strip()
    if not text:
        raise GoalError("invalid", "The goal objective cannot be empty.")
    if len(text) > MAX_OBJECTIVE_CHARS:
        raise GoalError(
            "invalid",
            f"The goal objective is limited to {MAX_OBJECTIVE_CHARS} characters "
            f"({len(text)} given). Point to a file for a longer specification.",
        )
    return text


def validate_budget(budget: int | None, max_budget: int | None) -> int | None:
    """The budget to store; under a cap, no budget means the cap."""
    if budget is None:
        return max_budget
    if budget <= 0:
        raise GoalError("invalid", "The token budget must be positive.")
    if max_budget is not None and budget > max_budget:
        raise GoalError(
            "invalid",
            f"The token budget cannot exceed {max_budget} tokens "
            "(max_goal_token_budget).",
        )
    return budget


def validate_cost_budget(budget: float | None) -> float | None:
    if budget is None:
        return None
    if not math.isfinite(budget) or budget <= 0:
        raise GoalError("invalid", "The cost budget must be a positive amount.")
    return budget


def is_unfinished(goal: PublicGoal) -> bool:
    return goal.status is not GoalStatus.COMPLETE


def budget_reached(goal: PublicGoal) -> bool:
    return (
        _token_budget_reached(goal)
        or _cost_budget_reached(goal)
        or _turn_budget_reached(goal)
        or _wall_clock_budget_reached(goal)
    )


def reached_budget(goal: PublicGoal) -> GoalBudget | None:
    """The budget the goal's counters reached.

    When several are reached, the earliest in token, cost, turn, wall-clock
    order wins.
    """
    if _token_budget_reached(goal):
        return GoalBudget.TOKEN
    if _cost_budget_reached(goal):
        return GoalBudget.COST
    if _turn_budget_reached(goal):
        return GoalBudget.TURN
    if _wall_clock_budget_reached(goal):
        return GoalBudget.WALL_CLOCK
    return None


def budget_name(budget: GoalBudget | None) -> str:
    """``budget`` as messages name it."""
    if budget is None:
        return "budget"
    return f"{budget.value} budget"


def _token_budget_reached(goal: PublicGoal) -> bool:
    return goal.token_budget is not None and goal.tokens_used >= goal.token_budget


def _cost_budget_reached(goal: PublicGoal) -> bool:
    return (
        goal.cost_budget_usd is not None
        and goal.cost is not None
        and goal.cost.amount_usd >= goal.cost_budget_usd
    )


def _turn_budget_reached(goal: PublicGoal) -> bool:
    return goal.turn_budget is not None and goal.turns_used >= goal.turn_budget


def _wall_clock_budget_reached(goal: PublicGoal) -> bool:
    return (
        goal.wall_clock_budget_ms is not None
        and goal.time_used_seconds * 1000 >= goal.wall_clock_budget_ms
    )


def create_goal(
    objective: str,
    *,
    token_budget: int | None,
    max_budget: int | None,
    now_ms: int,
    cost_budget_usd: float | None = None,
    goal_id: str | None = None,
    turn_budget: int | None = None,
    default_turn_budget: int | None = None,
) -> PublicGoal:
    # An explicit turn budget wins; otherwise a positive configured default
    # applies (goals.default_turn_budget: -1 or 0 leaves the goal unlimited).
    if turn_budget is None and (default_turn_budget or 0) > 0:
        turn_budget = default_turn_budget
    return PublicGoal(
        goal_id=goal_id or f"goal-{secrets.token_hex(8)}",
        revision=1,
        objective_revision=1,
        objective=normalize_objective(objective),
        status=GoalStatus.ACTIVE,
        token_budget=validate_budget(token_budget, max_budget),
        cost_budget_usd=validate_cost_budget(cost_budget_usd),
        turn_budget=turn_budget,
        created_at=now_ms,
        updated_at=now_ms,
    )


def apply_user_set(
    current: PublicGoal | None,
    request: GoalSetRequest,
    *,
    max_budget: int | None,
    now_ms: int,
    default_turn_budget: int | None = None,
) -> PublicGoal:
    """The goal after a user ``goal/set``, following the design's status table."""
    if (
        current is None
        and not request.replace
        and (
            request.expected_goal_id is not None
            or request.expected_revision is not None
        )
    ):
        # An edit of a goal that is gone (cleared, or completed) must not
        # create a new one. A replace overwrites nothing, so it still creates.
        raise GoalError("conflict", "The goal was cleared. Reload it.")
    if current is None or request.replace:
        return _create_or_replace(
            current,
            request,
            max_budget=max_budget,
            now_ms=now_ms,
            default_turn_budget=default_turn_budget,
        )
    _check_expected(current, request)
    if current.status is GoalStatus.COMPLETE:
        raise GoalError(
            "invalid", "This goal is complete. Set a new goal to start again."
        )
    goal = current
    if request.objective is not None:
        objective = normalize_objective(request.objective)
        if objective != goal.objective:
            goal = goal.model_copy(
                update={
                    "objective": objective,
                    "objective_revision": goal.objective_revision + 1,
                }
            )
    if not isinstance(request.token_budget, _KeepBudget):
        goal = _with_budget(
            goal, token_budget=validate_budget(request.token_budget, max_budget)
        )
    if not isinstance(request.cost_budget_usd, _KeepBudget):
        goal = _with_budget(
            goal, cost_budget_usd=validate_cost_budget(request.cost_budget_usd)
        )
    # Pausing a paused goal changes nothing, whoever paused it.
    if request.status == "paused" and goal.status is not GoalStatus.PAUSED:
        goal = _with_status(goal, GoalStatus.PAUSED, GoalStatusReason.USER)
    elif request.status == "active":
        goal = _resumed(goal)
    for field in ("pause_after_complete", "verify_disabled", "fresh_context"):
        value = getattr(request, field)
        if value is not None and value != getattr(goal, field):
            goal = goal.model_copy(update={field: value})
    if goal == current:
        return current
    return goal.model_copy(
        update={"revision": current.revision + 1, "updated_at": now_ms}
    )


def apply_model_status(
    current: PublicGoal, status: ModelGoalStatus, *, now_ms: int
) -> PublicGoal:
    """The goal after the model's ``update_goal``.

    A goal the budget stopped mid-turn can still be completed: that turn is
    the model's wrap-up, and the work it finishes must not be stranded. A
    paused or blocked goal resumes when the user asks to continue (ADR 0029).
    """
    if status == "active":
        if current.status is GoalStatus.ACTIVE:
            raise GoalError("invalid", "The goal is already active.")
        return _resumed(current).model_copy(
            update={"revision": current.revision + 1, "updated_at": now_ms}
        )
    wrapping_up = current.status is GoalStatus.BUDGET_LIMITED and status == "complete"
    if current.status is not GoalStatus.ACTIVE and not wrapping_up:
        raise GoalError(
            "conflict",
            f"The goal is {current.status.value}, not active: only an active "
            "goal can be completed, blocked or paused. To continue working on "
            'it, call update with status "active" to resume it.',
        )
    new_status = {
        "complete": GoalStatus.COMPLETE,
        "blocked": GoalStatus.BLOCKED,
        "paused": GoalStatus.PAUSED,
    }[status]
    return _with_status(current, new_status, GoalStatusReason.MODEL).model_copy(
        update={"revision": current.revision + 1, "updated_at": now_ms}
    )


def _create_or_replace(
    current: PublicGoal | None,
    request: GoalSetRequest,
    *,
    max_budget: int | None,
    now_ms: int,
    default_turn_budget: int | None = None,
) -> PublicGoal:
    if current is not None:
        _check_expected(current, request)
    if request.objective is None:
        raise GoalError("invalid", "A new goal needs an objective.")
    goal = create_goal(
        request.objective,
        token_budget=(
            None
            if isinstance(request.token_budget, _KeepBudget)
            else request.token_budget
        ),
        max_budget=max_budget,
        now_ms=now_ms,
        cost_budget_usd=(
            None
            if isinstance(request.cost_budget_usd, _KeepBudget)
            else request.cost_budget_usd
        ),
        default_turn_budget=default_turn_budget,
    )
    if request.fresh_context is not None:
        goal = goal.model_copy(update={"fresh_context": request.fresh_context})
    if request.status == "paused":
        goal = _with_status(goal, GoalStatus.PAUSED, GoalStatusReason.USER)
    return goal


def _check_expected(current: PublicGoal, request: GoalSetRequest) -> None:
    if request.expected_goal_id is not None and request.expected_goal_id != (
        current.goal_id
    ):
        raise GoalError("conflict", "The goal was replaced. Reload it and try again.")
    if request.expected_revision is not None and request.expected_revision != (
        current.revision
    ):
        raise GoalError("conflict", "The goal changed. Reload it and try again.")


def _with_budget(goal: PublicGoal, **budget: int | float | None) -> PublicGoal:
    """The goal with ``token_budget`` or ``cost_budget_usd`` changed, stopped
    or resumed as its budgets now say.
    """
    goal = goal.model_copy(update=budget)
    if goal.status is GoalStatus.ACTIVE and budget_reached(goal):
        return _with_status(goal, GoalStatus.BUDGET_LIMITED, None)
    if goal.status is not GoalStatus.BUDGET_LIMITED:
        return goal
    if not budget_reached(goal):
        return _with_status(goal, GoalStatus.ACTIVE, None)
    if goal.reached_budget is GoalBudget.TOKEN and _token_budget_reached(goal):
        return goal
    if goal.reached_budget is GoalBudget.COST and _cost_budget_reached(goal):
        return goal
    # Still stopped, by the other budget now.
    return _with_status(goal, GoalStatus.BUDGET_LIMITED, None)


def _resumed(goal: PublicGoal) -> PublicGoal:
    if goal.status is GoalStatus.ACTIVE:
        return goal
    if goal.status is GoalStatus.BUDGET_LIMITED:
        raise GoalError(
            "invalid",
            f"The goal reached its {budget_name(goal.reached_budget)}. Raise or "
            "remove the budget to resume it.",
        )
    if budget_reached(goal):
        return _with_status(goal, GoalStatus.BUDGET_LIMITED, None)
    return _with_status(goal, GoalStatus.ACTIVE, None)


def _with_status(
    goal: PublicGoal, status: GoalStatus, reason: GoalStatusReason | None
) -> PublicGoal:
    return goal.model_copy(
        update={
            "status": status,
            "status_reason": reason,
            "reached_budget": (
                reached_budget(goal) if status is GoalStatus.BUDGET_LIMITED else None
            ),
        }
    )
