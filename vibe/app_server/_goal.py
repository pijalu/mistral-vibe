"""The ``goal/*`` API and the model's goal tools.

The app server owns the goal: clients render ``PublicSession.goal`` and send
``goal/*`` requests, the model reads and ends the goal through its tools. Every
mutation goes through one store, persisted before it returns.
"""

from __future__ import annotations

from html import escape
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from vibe.app_server._dispatch import DispatchResult, method_not_found, validate_params
from vibe.app_server._goal_engine import with_running_turns
from vibe.app_server._goal_judge import GoalJudge, build_judge_input
from vibe.app_server._goal_queue import GoalQueueStore, UpcomingGoalInput
from vibe.app_server._goal_state import (
    KEEP_BUDGET,
    CompleteOutcome,
    GoalError,
    GoalSetRequest,
    ModelGoalStatus,
    add_goal_todo,
    apply_model_status,
    apply_user_set,
    begin_completion,
    create_goal,
    is_unfinished,
    normalize_objective,
    replace_goal_todos,
    should_promote_paused,
    update_goal_todo,
    validate_budget,
    validate_cost_budget,
)
from vibe.app_server._goal_store import GoalAccounting, GoalStoreError, UnifiedGoalStore
from vibe.app_server._goal_verify import VerifyCommandExecutor
from vibe.app_server._goal_watchdog import (
    UNBLOCK_COMPLETION_CRITERION,
    build_block_handoff,
    build_unblock_objective,
    confirmation_unavailable_error,
    requires_confirmation,
    should_spawn_unblock,
)
from vibe.app_server._model import ProtocolModel
from vibe.app_server._session_backend_port import SessionBackendError
from vibe.app_server._time import now_ms
from vibe.app_server.models import (
    DoneGateMode,
    GoalBudget,
    GoalCost,
    GoalStatus,
    GoalStatusReason,
    GoalTodoItem,
    PublicGoal,
    UpcomingGoal,
    VerifyEvidence,
)
from vibe.app_server.protocol import (
    GoalClearParams,
    GoalClearResponse,
    GoalGetParams,
    GoalGetResponse,
    GoalQueueAppendParams,
    GoalQueueAppendResponse,
    GoalQueueClearParams,
    GoalQueueClearResponse,
    GoalQueueListParams,
    GoalQueueListResponse,
    GoalQueueRemoveParams,
    GoalQueueRemoveResponse,
    GoalQueueReorderParams,
    GoalQueueReorderResponse,
    GoalQueueUpdateParams,
    GoalQueueUpdateResponse,
    GoalSetParams,
    GoalSetResponse,
    GoalVerifyParams,
    GoalVerifyResponse,
    ProtocolErrorCode,
)

__all__ = [
    "CREATE_GOAL_TOOL_NAME",
    "GET_GOAL_TOOL_NAME",
    "GOAL_TOOL_DESCRIPTION",
    "GOAL_TOOL_NAMES",
    "GOAL_UNIFIED_TOOL_NAME",
    "UPDATE_GOAL_TOOL_NAME",
    "CreateGoalArgs",
    "GetGoalArgs",
    "GoalChange",
    "GoalController",
    "GoalHost",
    "GoalToolArgs",
    "GoalToolResult",
    "UpdateGoalArgs",
    "create_goal_tool_description",
    "goal_tool_description",
    "infer_goal_action",
]

GET_GOAL_TOOL_NAME = "get_goal"
CREATE_GOAL_TOOL_NAME = "create_goal"
UPDATE_GOAL_TOOL_NAME = "update_goal"
GOAL_UNIFIED_TOOL_NAME = "goal"
GOAL_TOOL_NAMES = (
    GET_GOAL_TOOL_NAME,
    CREATE_GOAL_TOOL_NAME,
    UPDATE_GOAL_TOOL_NAME,
    GOAL_UNIFIED_TOOL_NAME,
)

type GoalChangeSource = Literal["user", "model"]

# --- Unified goal tool (ADR 0025) ---

GoalAction = Literal[
    "create",
    "update",
    "get",
    "set_budget",
    "add_todo",
    "update_todo",
    "list",
    "cancel",
    "reorder",
    "postpone",
    "promote",
]


class GoalToolArgs(BaseModel):
    """Unified input for the `goal` tool; `action` selects which fields apply.

    When `action` is omitted, it is inferred from payload fields so the call
    does what the model obviously meant instead of erroring.
    """

    model_config = ConfigDict(extra="forbid")

    action: GoalAction | None = None
    objective: str | None = None
    objectives: list[str] | None = None
    completion_criterion: str | None = None
    verify_command: str | None = None
    verify_timeout: str | None = None
    replace: bool = False
    fresh_context: bool | None = None
    handover: str | None = None
    status: Literal["active", "complete", "paused", "blocked"] | None = None
    reason: str | None = None
    expectation: str | None = None
    value: float | None = None
    unit: (
        Literal["turns", "tokens", "milliseconds", "seconds", "minutes", "hours"] | None
    ) = None
    goal_id: str | None = Field(
        default=None,
        description=(
            "The goal's id: the active goal's for get and update (a mismatch "
            "fails instead of silently targeting the wrong goal), a queued "
            "goal's for reorder and promote (ids from list)."
        ),
    )
    direction: Literal["up", "down"] | None = None
    priority: Literal["front"] | None = None
    todo_title: str | None = None
    todo_id: str | None = None
    todo_status: Literal["pending", "in_progress", "done"] | None = None
    token_budget: int | None = None


def infer_goal_action(args: GoalToolArgs) -> GoalAction:
    """Infer the intended action from payload fields when `action` is omitted.

    Priority order (first match wins): status → update, objective → create,
    verify_command → update, todo_title → add_todo, todo_id/todo_status →
    update_todo, goal_id+direction → reorder, value/unit → set_budget,
    default → get. A bare goal_id falls through to get: cancel is destructive
    and is never inferred.
    """
    if args.action is not None:
        return args.action
    rules: list[tuple[bool, GoalAction]] = [
        (args.status is not None, "update"),
        (args.objective is not None or bool(args.objectives), "create"),
        (args.verify_command is not None, "update"),
        (args.todo_title is not None, "add_todo"),
        (args.todo_id is not None or args.todo_status is not None, "update_todo"),
        (args.goal_id is not None and args.direction is not None, "reorder"),
        (args.value is not None or args.unit is not None, "set_budget"),
    ]
    for matches, action in rules:
        if matches:
            return action
    return "get"


def _remaining_objectives(args: GoalToolArgs) -> list[str]:
    """The objectives after the primary one, in queue order."""
    if not args.objectives:
        return []
    if args.objective is not None:
        return list(args.objectives)
    return list(args.objectives[1:])


_BUDGET_UNITS: dict[str, tuple[str, float]] = {
    "tokens": ("token_budget", 1.0),
    "turns": ("turn_budget", 1.0),
    "milliseconds": ("wall_clock_budget_ms", 1.0),
    "seconds": ("wall_clock_budget_ms", 1_000.0),
    "minutes": ("wall_clock_budget_ms", 60_000.0),
    "hours": ("wall_clock_budget_ms", 3_600_000.0),
}


def _budget_update(
    unit: str, value: float | None, *, max_token_budget: int | None
) -> tuple[str, int | None]:
    """The (field, value) a set_budget call applies; a None value clears it."""
    field, multiplier = _BUDGET_UNITS[unit]
    if value is None:
        return field, None
    converted = value * multiplier
    if converted <= 0 or converted != int(converted):
        raise GoalError(
            "invalid", f"The {unit} budget must convert to a positive whole number."
        )
    if field == "token_budget":
        return field, validate_budget(int(converted), max_token_budget)
    return field, int(converted)


def _combined_handover(own: str | None, evidence: str) -> str | None:
    """The promoted goal's handover: its own queued note and the predecessor's
    completion evidence, combined when both exist so neither suppresses the
    other. A single source passes through unchanged.
    """
    if own and evidence.strip():
        return (
            "Completion evidence from the previous goal:\n"
            f"{evidence.strip()}\n\n"
            "Note queued with this goal:\n"
            f"{own}"
        )
    return own or evidence or None


def _upcoming_input(
    goal: PublicGoal, *, handover: str | None = None
) -> UpcomingGoalInput:
    """The queue entry preserving every settable field of ``goal`` (ADR 0027).

    ``handover`` overrides the goal's own note when given (unblock handoff).
    Goal todos are deliberately not carried — they die with the goal (ADR 0028).
    """
    return UpcomingGoalInput(
        objective=goal.objective,
        goal_id=goal.goal_id,
        name=goal.name,
        completion_criterion=goal.completion_criterion,
        verify_command=goal.verify_command,
        verify_timeout_ms=goal.verify_timeout_ms,
        fresh_context=goal.fresh_context,
        handover=goal.handover if handover is None else handover,
        token_budget=goal.token_budget,
        cost_budget_usd=goal.cost_budget_usd,
        verify_disabled=goal.verify_disabled,
        pause_after_complete=goal.pause_after_complete,
        kind=goal.kind,
        turn_budget=goal.turn_budget,
        wall_clock_budget_ms=goal.wall_clock_budget_ms,
        tokens_used=goal.tokens_used,
        time_used_seconds=goal.time_used_seconds,
        turns_used=goal.turns_used,
    )


class GoalChange(BaseModel):
    """One committed change, for the host to publish and tell the model."""

    model_config = ConfigDict(frozen=True)

    source: GoalChangeSource
    action: Literal[
        "set", "edit", "pause", "resume", "clear", "complete", "block", "promoted"
    ]
    previous: PublicGoal | None
    goal: PublicGoal | None
    # The turn whose tool call made a model change, when known.
    turn_id: str | None = None


class GoalHost(Protocol):
    """What ``GoalController`` needs of its session."""

    def require_session(self, session_id: str) -> None:
        """Raise if ``session_id`` is not this root session."""
        ...

    def goals_available(self) -> bool:
        """Whether this session may hold a goal (interactive, not headless)."""
        ...

    def max_token_budget(self) -> int | None:
        """``max_goal_token_budget``, read per call so ``/config`` applies."""
        ...

    def cost_budget_available(self) -> bool:
        """Whether the session model has prices, so a cost budget can apply."""
        ...

    def goal_changed(self, change: GoalChange) -> None:
        """Publish a committed change; never raises."""
        ...

    def record_goal_event(self, name: str, properties: dict[str, Any]) -> None:
        """Send a goal telemetry event; never raises."""
        ...


class GetGoalArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateGoalArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: str = Field(
        description="The objective, in the user's words. Concrete and checkable."
    )
    token_budget: int | None = Field(
        default=None,
        description="Token budget for the goal. Omit unless the user asked for one.",
    )
    completion_criterion: str | None = Field(
        default=None,
        description=(
            "A recorded done-condition. When set, completion is gated: the first "
            "complete call is challenged, and a verify command (if recorded) must "
            "pass. Record one when a command or check can prove the work."
        ),
    )
    verify_command: str | None = Field(
        default=None,
        description=(
            "A shell command that proves completion (exit 0 = pass). Executed "
            "after you confirm completion. Record one when a command can verify "
            "the work, e.g. 'uv run pytest tests/'."
        ),
    )
    fresh_context: bool | None = Field(
        default=None,
        description=(
            "Run continuation turns on a clean context (objective + handover "
            "only). Omit for the configured default."
        ),
    )
    handover: str | None = Field(
        default=None,
        description=(
            "A note this goal receives at start, delivered in its handover "
            "block (for example key details from a predecessor). When queueing "
            "several objectives, it applies to the first. Omit for none."
        ),
    )


class UpdateGoalArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ModelGoalStatus = Field(
        description=(
            "complete: every requirement is met and checked. blocked: the same "
            "blocker stopped progress for 3 goal turns in a row and only the user "
            "or an external change can lift it. paused: only when the user "
            "explicitly asked to pause the goal."
        )
    )
    reason: str | None = Field(
        default=None,
        description=(
            "Why this transition. Required for blocked and paused. For complete "
            "with a recorded criterion, cite the concrete evidence (commands run, "
            "tests passing, files changed)."
        ),
    )
    expectation: str | None = Field(
        default=None,
        description=(
            "For blocked: exactly what input or change would unblock the goal. "
            "Required when status is blocked."
        ),
    )
    goal_id: str | None = Field(
        default=None,
        description=(
            "The active goal's id. When given and it does not match the active "
            "goal, the call fails with a conflict instead of silently targeting "
            "the wrong goal."
        ),
    )


# ``PublicGoal`` as the goal tools return it: its cost as one amount, without
# the per-model breakdown and the reached budget clients show. Every session's
# tool schema carries this model, so it stays small: a comment, not a
# docstring, which the schema would carry as its description.
class GoalToolGoal(PublicGoal):
    cost: SkipJsonSchema[GoalCost | None] = Field(default=None, exclude=True)
    reached_budget: SkipJsonSchema[GoalBudget | None] = Field(
        default=None, exclude=True
    )
    cost_usd: float | None = Field(default=None, exclude_if=lambda value: value is None)

    @classmethod
    def of(cls, goal: PublicGoal) -> GoalToolGoal:
        cost_usd = None if goal.cost is None else goal.cost.amount_usd
        return cls.model_validate({**dict(goal), "cost_usd": cost_usd})


# One queued goal as the goal tools return it: enough to see it and target it
# with reorder or promote. Every session's tool schema carries this model, so
# it stays small: a comment, not a docstring, which the schema would carry.
class GoalToolQueueItem(BaseModel):
    goal_id: str
    objective: str
    completion_criterion: str | None = None
    fresh_context: bool = False
    handover: str | None = None
    token_budget: int | None = None
    turn_budget: int | None = None

    @classmethod
    def of(cls, goal: UpcomingGoal) -> GoalToolQueueItem:
        return cls(
            goal_id=goal.id,
            objective=goal.objective,
            completion_criterion=goal.completion_criterion,
            fresh_context=goal.fresh_context,
            handover=goal.handover,
            token_budget=goal.token_budget,
            turn_budget=goal.turn_budget,
        )


class GoalToolResult(BaseModel):
    goal: GoalToolGoal | None
    remaining_tokens: int | None = None
    instructions: str | None = None
    verification: VerifyEvidence | None = None
    queue: list[GoalToolQueueItem] | None = Field(
        default=None,
        description=(
            "The queued goals with their ids, objective, handover and budgets; "
            "null when this result does not carry the queue — call list for the "
            "queue view. An empty list means the queue is empty."
        ),
    )


GET_GOAL_TOOL_DESCRIPTION = (
    "Read the session's current goal: objective, status, token usage and budget."
)


def create_goal_tool_description(hints: Literal["off", "default", "strong"]) -> str:
    """The create-goal description; ``hints="off"`` drops the usage urging."""
    urging = (
        " Put non-trivial multi-step work in a goal even when nobody asked: "
        "a recorded completion criterion and verify command prove the result "
        "instead of you asserting it."
        if hints != "off"
        else ""
    )
    return (
        "Create a durable goal that Vibe keeps working on between turns until it is "
        f"complete.{urging} Fails when an unfinished goal exists; never end that "
        "goal to make room for a new one."
    )


CREATE_GOAL_TOOL_DESCRIPTION = create_goal_tool_description("default")

UPDATE_GOAL_TOOL_DESCRIPTION = (
    "End the active goal. Mark it complete only after checking every requirement "
    "of the objective against real evidence. When a completion criterion is "
    "recorded, the first complete call may be challenged: audit the criterion, "
    "then call complete again with the evidence. Mark it blocked only when the "
    "same blocker stopped progress for 3 goal turns in a row, with a reason and "
    "what would unblock it. Pause it only when the user explicitly asked. Never "
    "end a goal to make room for another one. Any other change belongs to the user."
)


# Unified goal tool description (ADR 0025, 0029).
def goal_tool_description(hints: Literal["off", "default", "strong"]) -> str:
    """The unified goal tool's description; ``hints="off"`` drops the usage urging."""
    urging = (
        "\n\nPut non-trivial multi-step work in a goal even when nobody asked: the done-gate \
is the point — a recorded completion criterion and verify command prove the \
result (exit 0 + evidence) instead of you asserting it. Record both when a \
command can prove the work."
        if hints != "off"
        else ""
    )
    return f"""\
Manage the session's goal list: 1 ACTIVE goal pursued autonomously; a durable \
queue auto-starts the next on complete. Cancel never starts the next goal.{urging}

Actions (omit `action` and it is inferred from the fields you send):
- create: objective (or objectives[] for batch); with no unfinished goal the \
first activates and the rest queue at the back; with an unfinished goal present \
every objective queues (a single objective still fails closed as a replace \
attempt). Options: completionCriterion, verifyCommand, freshContext, handover, \
priority:"front", token_budget. freshContext and handover apply to the first \
objective; other actions reject them.
- update: status (active|complete|blocked|paused) + reason; blocked also needs \
expectation (what unblocks it). Status active resumes a paused or blocked goal \
(typically when the user asks to continue). Complete with a recorded criterion \
is challenged first when the done-gate is enabled (goals.done_gate) — audit, \
then call again with evidence in `reason`.
- get: current goal + budget + todos.
- list: active goal + the queue — each queued goal with its id, objective, \
handover and budgets; the ids target reorder and promote.
- set_budget: value + unit (turns|tokens|milliseconds|seconds|minutes|hours).
- add_todo: todoTitle — decompose the goal into ordered steps.
- update_todo: todoId + todoStatus (pending|in_progress|done).
- reorder: goalId + direction (up|down) — move a queued goal.
- postpone: demote the active goal to the back of the queue; next starts.
- promote: goalId — activate a queued goal now; current demotes to front.
- cancel: USER-ONLY — ask the user to clear the goal instead.

Complete (ENFORCED): only when every requirement is met and checked against \
real evidence. For a goal with a recorded criterion, the done-gate \
(goals.done_gate: evidence — the default — verify, or off) requires a reason \
citing evidence; verify mode also challenges the first attempt and must see the \
verify command exit 0. Open todos block gated completion. \
Writing "the goal is complete" in prose does NOT end it — the driver starts \
another turn. Call update with status "complete" in the same turn.

User-only operations (never do these autonomously): cancel, replace, clear \
queue, disable or re-scope verifyCommand, drop a criterion or todo instead of \
doing it. If there is no interactive user, report the situation — do not retry."""


GOAL_TOOL_DESCRIPTION = goal_tool_description("default")

_COMPLETION_REPORT = (
    "The goal is complete. In your final answer, report each requirement of the "
    "objective with the evidence that it is met, then the tokens and time used."
)


class GoalController:
    def __init__(
        self,
        host: GoalHost,
        store: UnifiedGoalStore,
        *,
        done_gate: DoneGateMode = DoneGateMode.OFF,
        verify_executor: VerifyCommandExecutor | None = None,
        verify_commands_enabled: bool = True,
        queue: GoalQueueStore | None = None,
        auto_unblock_enabled: bool = True,
        max_verify_failures: int = 3,
        judge: GoalJudge | None = None,
        default_turn_budget: int | None = None,
    ) -> None:
        self._host = host
        self._store = store
        self._done_gate = done_gate
        self._verify_executor = verify_executor
        self._verify_commands_enabled = verify_commands_enabled
        self._queue = queue
        self._auto_unblock_enabled = auto_unblock_enabled
        self._max_verify_failures = max_verify_failures
        self._judge = judge
        self._default_turn_budget = default_turn_budget
        # In-memory only: pending done-gate challenge and verify failure streak.
        # A session restart re-arms the challenge and resets the streak.
        self._pending_verification: dict[str, bool] = {}
        self._verify_failures: dict[str, int] = {}
        self._unblock_spawns: int = 0

    @property
    def goal(self) -> PublicGoal | None:
        return self._store.goal

    async def dispatch(self, method: str, raw_params: dict[str, Any]) -> DispatchResult:
        try:
            match method:
                case "goal/get":
                    get = validate_params(GoalGetParams, raw_params)
                    self._host.require_session(get.session_id)
                    response: ProtocolModel = GoalGetResponse(
                        goal=with_running_turns(
                            self._store.goal, self._store.accounting
                        )
                    )
                case "goal/set":
                    response = await self._set(
                        validate_params(GoalSetParams, raw_params)
                    )
                case "goal/clear":
                    response = await self._clear(
                        validate_params(GoalClearParams, raw_params)
                    )
                case "goal/queue/list":
                    response = self._queue_list(
                        validate_params(GoalQueueListParams, raw_params)
                    )
                case "goal/queue/append":
                    response = await self._queue_append(
                        validate_params(GoalQueueAppendParams, raw_params)
                    )
                case "goal/queue/remove":
                    response = await self._queue_remove(
                        validate_params(GoalQueueRemoveParams, raw_params)
                    )
                case "goal/queue/reorder":
                    response = await self._queue_reorder(
                        validate_params(GoalQueueReorderParams, raw_params)
                    )
                case "goal/queue/update":
                    response = await self._queue_update(
                        validate_params(GoalQueueUpdateParams, raw_params)
                    )
                case "goal/queue/clear":
                    response = await self._queue_clear(
                        validate_params(GoalQueueClearParams, raw_params)
                    )
                case "goal/verify":
                    response = await self._verify(
                        validate_params(GoalVerifyParams, raw_params)
                    )
                case _:
                    raise method_not_found(method)
        except GoalError as exc:
            raise SessionBackendError(
                ProtocolErrorCode.CONFLICT
                if exc.kind == "conflict"
                else ProtocolErrorCode.INVALID_PARAMS,
                str(exc),
            ) from exc
        except GoalStoreError as exc:
            raise SessionBackendError(
                ProtocolErrorCode.INTERNAL_ERROR, str(exc)
            ) from exc
        return DispatchResult(response)

    async def _set(self, params: GoalSetParams) -> GoalSetResponse:
        self._require_available(params.session_id)
        request = GoalSetRequest(
            objective=params.objective,
            status=params.status,
            token_budget=(
                params.token_budget
                if "token_budget" in params.model_fields_set
                else KEEP_BUDGET
            ),
            cost_budget_usd=(
                params.cost_budget_usd
                if "cost_budget_usd" in params.model_fields_set
                else KEEP_BUDGET
            ),
            replace=params.replace,
            expected_goal_id=params.expected_goal_id,
            expected_revision=params.expected_revision,
            pause_after_complete=params.pause_after_complete,
            verify_disabled=params.verify_disabled,
            fresh_context=params.fresh_context,
        )
        unpriced = (
            params.cost_budget_usd is not None
            and not self._host.cost_budget_available()
        )
        changes: list[GoalChange] = []
        live: list[PublicGoal | None] = []
        max_budget = self._host.max_token_budget()

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            # Checked here, after the store returned the answer of a request
            # it already applied: a retry succeeds after a model switch.
            if unpriced:
                raise GoalError(
                    "invalid",
                    "The current model has no configured prices, so a cost "
                    "budget cannot be enforced. Set input and output prices for "
                    "the model, or use a token budget.",
                )
            # Budgets are checked against the running turns too, which can
            # have stopped the goal already; their charge stays for turn end.
            counted = with_running_turns(current, accounting)
            goal = apply_user_set(
                counted,
                request,
                max_budget=max_budget,
                now_ms=now_ms(),
                default_turn_budget=self._default_turn_budget,
            )
            if current is not None and goal.goal_id == current.goal_id:
                goal = goal.model_copy(
                    update={
                        "tokens_used": current.tokens_used,
                        "time_used_seconds": current.time_used_seconds,
                        "cost": current.cost,
                    }
                )
            if goal == current:
                live.append(with_running_turns(current, accounting))
                return current, accounting
            if current is None or goal.goal_id != current.goal_id:
                accounting = GoalAccounting()
            elif goal.status is GoalStatus.ACTIVE and current.status is not (
                GoalStatus.ACTIVE
            ):
                accounting = accounting.model_copy(
                    update={"no_progress_streak": 0, "failure_streak": 0}
                )
            # Adding or removing a cost budget changes whether unpriced usage
            # alone shows as a cost.
            goal = goal.model_copy(
                update={
                    "cost": accounting.spend.cost(
                        cost_budgeted=goal.cost_budget_usd is not None
                    )
                }
            )
            if current is not None and goal.status is not current.status:
                # ADR 0026: a status change resets the verify failure streak.
                self._reset_verification_streak(goal.goal_id)
            changes.append(
                GoalChange(
                    source="user",
                    action=_user_action(current, goal),
                    previous=current,
                    goal=goal,
                )
            )
            live.append(with_running_turns(goal, accounting))
            return goal, accounting

        # The goal as clients see it, its running turns counted.
        result = await self._store.mutate(
            mutation,
            receipt_key=_receipt_key("set", params.idempotency_key),
            respond=lambda goal: GoalSetResponse(
                goal=_required(live[-1] if live else goal)
            ),
            encode=lambda response: response.model_dump(mode="json"),
            decode=lambda value: GoalSetResponse.model_validate(value),
        )
        for change in changes:
            self._host.goal_changed(change)
        return result

    async def _clear(self, params: GoalClearParams) -> GoalClearResponse:
        self._require_available(params.session_id)
        changes: list[GoalChange] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is None:
                return None, accounting
            if current.goal_id != params.expected_goal_id:
                raise GoalError(
                    "conflict", "The goal was replaced. Reload it and try again."
                )
            changes.append(
                GoalChange(source="user", action="clear", previous=current, goal=None)
            )
            return None, GoalAccounting()

        result = await self._store.mutate(
            mutation,
            receipt_key=_receipt_key("clear", params.idempotency_key),
            respond=lambda _goal: GoalClearResponse(cleared=bool(changes)),
            encode=lambda response: response.model_dump(mode="json"),
            decode=lambda value: GoalClearResponse.model_validate(value),
        )
        for change in changes:
            self._host.goal_changed(change)
        # ADR 0027: cancellation promotes the queue head as PAUSED — it never
        # auto-starts the next goal.
        if changes and self._queue is not None and len(self._queue) > 0:
            await self._promote_next(paused=True, source="user")
        return result

    async def _verify(self, params: GoalVerifyParams) -> GoalVerifyResponse:
        """Run the current goal's verify command on demand."""
        self._require_available(params.session_id)
        goal = self._store.goal
        if goal is None:
            raise GoalError("invalid", "No goal is set.")
        if goal.goal_id != params.expected_goal_id:
            raise GoalError(
                "conflict", "The goal was replaced. Reload it and try again."
            )
        command = goal.verify_command
        if not command:
            raise GoalError("invalid", "This goal has no verify command recorded.")
        if goal.verify_disabled:
            raise GoalError("invalid", "Verification is disabled for this goal.")
        if not self._verify_commands_enabled or self._verify_executor is None:
            raise GoalError("invalid", "Verify commands are not enabled.")
        outcome = await self._verify_executor.verify(
            command, timeout_ms=goal.verify_timeout_ms or 0
        )
        if outcome.ok:
            message = f"Verification passed: `{command}`"
        elif outcome.timed_out:
            message = (
                f"Verification timed out after {outcome.timeout_ms}ms: `{command}`"
            )
        else:
            detail = outcome.output[-500:] if outcome.output else "no output"
            message = (
                f"Verification failed: `{command}` exited non-zero.\n"
                f"Output tail:\n{detail}"
            )
        return GoalVerifyResponse(
            goal=_required(with_running_turns(goal, self._store.accounting)),
            verified=outcome.ok,
            message=message,
        )

    def _queue_list(self, params: GoalQueueListParams) -> GoalQueueListResponse:
        """List the active goal and all queued goals."""
        self._require_available(params.session_id)
        queue_items = self._queue.read() if self._queue is not None else []
        return GoalQueueListResponse(
            goals=queue_items,
            active_goal=with_running_turns(self._store.goal, self._store.accounting),
        )

    async def _queue_append(
        self, params: GoalQueueAppendParams
    ) -> GoalQueueAppendResponse:
        """Append (or prepend) a goal to the queue."""
        self._require_available(params.session_id)
        if self._queue is None:
            raise GoalError("invalid", "Goal queue is not available.")

        item = UpcomingGoalInput(
            objective=params.objective,
            name=params.name,
            completion_criterion=params.completion_criterion,
            verify_command=params.verify_command,
            verify_timeout_ms=params.verify_timeout_ms,
            fresh_context=params.fresh_context,
            handover=params.handover,
        )
        if params.prepend:
            goals = await self._queue.prepend(item, now_ms=now_ms())
        else:
            goals = await self._queue.append(item, now_ms=now_ms())
        return GoalQueueAppendResponse(goals=goals)

    async def _queue_remove(
        self, params: GoalQueueRemoveParams
    ) -> GoalQueueRemoveResponse:
        """Remove a goal from the queue by ID."""
        self._require_available(params.session_id)
        if self._queue is None:
            raise GoalError("invalid", "Goal queue is not available.")
        goals, removed = await self._queue.remove(params.goal_id)
        return GoalQueueRemoveResponse(goals=goals, removed=removed)

    async def _queue_reorder(
        self, params: GoalQueueReorderParams
    ) -> GoalQueueReorderResponse:
        """Move a queued goal up or down."""
        self._require_available(params.session_id)
        if self._queue is None:
            raise GoalError("invalid", "Goal queue is not available.")
        goals = await self._queue.move(params.goal_id, params.direction)
        return GoalQueueReorderResponse(goals=goals)

    async def _queue_update(
        self, params: GoalQueueUpdateParams
    ) -> GoalQueueUpdateResponse:
        """Update a queued goal's editable fields (user RPC, ADR 0027).

        Fields the client sent are applied; an explicit null clears, an absent
        field keeps its value (model_fields_set semantics, like goal/set).
        """
        self._require_available(params.session_id)
        if self._queue is None:
            raise GoalError("invalid", "Goal queue is not available.")
        sent = params.model_fields_set
        fields: dict[str, Any] = {}
        if "objective" in sent:
            if params.objective is None or not params.objective.strip():
                raise GoalError("invalid", "objective must be a non-empty string.")
            fields["objective"] = normalize_objective(params.objective)
        if "name" in sent:
            fields["name"] = params.name
        if "token_budget" in sent:
            fields["token_budget"] = validate_budget(
                params.token_budget, self._host.max_token_budget()
            )
        if "cost_budget_usd" in sent:
            fields["cost_budget_usd"] = validate_cost_budget(params.cost_budget_usd)
        if "handover" in sent:
            fields["handover"] = params.handover
        if "fresh_context" in sent:
            # An explicit null clears to the default, like an absent field on create.
            fields["fresh_context"] = bool(params.fresh_context)
        goals, updated = await self._queue.update(
            params.goal_id, fields, now_ms=now_ms()
        )
        self._host.record_goal_event(
            "vibe.goal_queue_updated", {"fields": sorted(fields)}
        )
        return GoalQueueUpdateResponse(goals=goals, updated=updated)

    async def _queue_clear(
        self, params: GoalQueueClearParams
    ) -> GoalQueueClearResponse:
        """Clear all queued goals."""
        self._require_available(params.session_id)
        if self._queue is None:
            raise GoalError("invalid", "Goal queue is not available.")
        cleared = await self._queue.clear()
        return GoalQueueClearResponse(cleared=cleared)

    async def run_tool(
        self,
        tool_name: str,
        arguments: object,
        *,
        call_id: str,
        turn_id: str | None = None,
    ) -> GoalToolResult:
        """Run one model goal tool. A ``GoalError`` reaches the model as a failure.

        ``turn_id`` is the turn that called it. Results count the goal's running
        turns, so the model reports what the goal really used.
        """
        if not self._host.goals_available():
            raise GoalError("invalid", "Goals are not available in this session.")
        match tool_name:
            case "get_goal":
                GetGoalArgs.model_validate(arguments)
                return _tool_result(
                    with_running_turns(self._store.goal, self._store.accounting)
                )
            case "create_goal":
                return await self._create_by_model(
                    CreateGoalArgs.model_validate(arguments),
                    call_id=call_id,
                    turn_id=turn_id,
                )
            case "update_goal":
                return await self._update_by_model(
                    UpdateGoalArgs.model_validate(arguments),
                    call_id=call_id,
                    turn_id=turn_id,
                )
            case "goal":
                return await self._run_unified(
                    GoalToolArgs.model_validate(arguments),
                    call_id=call_id,
                    turn_id=turn_id,
                )
            case _:
                raise GoalError("invalid", f"Unknown goal tool: {tool_name}")

    def _get_unified(self, args: GoalToolArgs) -> GoalToolResult:
        """The active goal; a mismatched goal_id fails loudly instead of
        silently returning the wrong goal.
        """
        current = with_running_turns(self._store.goal, self._store.accounting)
        if args.goal_id is not None and (
            current is None or current.goal_id != args.goal_id
        ):
            active = (
                f"the active goal is {current.goal_id!r}"
                if current is not None
                else "there is no active goal"
            )
            raise GoalError(
                "invalid",
                f"No active goal with id {args.goal_id!r}: {active}. Use list to "
                "see the active goal and the queued goals with their ids.",
            )
        return _tool_result(current)

    async def _run_unified(  # noqa: PLR0911 - action dispatcher, one return per action
        self, args: GoalToolArgs, *, call_id: str, turn_id: str | None
    ) -> GoalToolResult:
        """Dispatch a unified `goal` tool call to the inferred action handler."""
        action = infer_goal_action(args)
        if action != "create" and (
            args.handover is not None or args.fresh_context is not None
        ):
            raise GoalError(
                "invalid",
                "fresh_context and handover are create fields: pass them with "
                "action create (they apply to the first objective). A queued "
                "goal's handover can be edited by the user in /goal list.",
            )
        match action:
            case "get":
                return self._get_unified(args)
            case "create":
                return await self._create_unified(
                    args, call_id=call_id, turn_id=turn_id
                )
            case "update":
                return await self._update_unified(
                    args, call_id=call_id, turn_id=turn_id
                )
            case "add_todo":
                return await self._add_todo_by_model(args, call_id=call_id)
            case "update_todo":
                return await self._update_todo_by_model(args, call_id=call_id)
            case "list":
                return self._list_with_queue()
            case "cancel":
                return await self._cancel_by_model(args, call_id=call_id)
            case "reorder":
                return await self._reorder_by_model(args, call_id=call_id)
            case "postpone":
                return await self._postpone_by_model(args, call_id=call_id)
            case "promote":
                return await self._promote_by_model(args, call_id=call_id)
            case "set_budget":
                return await self._set_budget_by_model(args, call_id=call_id)
            case _:
                raise GoalError(
                    "invalid",
                    f"Action {action!r} is not yet available. "
                    "Available: get, list, create, update, set_budget, add_todo, "
                    "update_todo, cancel, reorder, postpone, promote.",
                )

    def _list_with_queue(self) -> GoalToolResult:
        """Return the current goal plus the queue, each queued goal with its id."""
        result = _tool_result(
            with_running_turns(self._store.goal, self._store.accounting)
        )
        if self._queue is None:
            return result
        queued = self._queue.read()
        return result.model_copy(
            update={
                "queue": [GoalToolQueueItem.of(goal) for goal in queued],
                "instructions": (
                    f"Queue: {len(queued)} goal(s) waiting; reorder or promote by "
                    "goal_id."
                    if queued
                    else "Queue is empty."
                ),
            }
        )

    async def _cancel_by_model(
        self, args: GoalToolArgs, *, call_id: str
    ) -> GoalToolResult:
        """Cancel the active goal or a queued goal. User-confirmed operation."""
        # Cancel is a user-only operation (ADR 0025): it removes the proof of
        # work. Fail closed when no interactive user is available.
        if requires_confirmation("cancel"):
            raise confirmation_unavailable_error("cancel")
        raise GoalError("invalid", "Unreachable.")

    async def _reorder_by_model(
        self, args: GoalToolArgs, *, call_id: str
    ) -> GoalToolResult:
        """Move a queued goal up or down."""
        if self._queue is None:
            raise GoalError("invalid", "No goal queue is configured.")
        if not args.goal_id or not args.direction:
            raise GoalError("invalid", "reorder requires goal_id and direction.")
        if args.goal_id not in {goal.id for goal in self._queue.read()}:
            raise GoalError(
                "invalid",
                f"No queued goal with id {args.goal_id!r}. Use list to see the queue.",
            )
        await self._queue.move(args.goal_id, args.direction)
        return self._list_with_queue()

    async def _postpone_by_model(
        self, args: GoalToolArgs, *, call_id: str
    ) -> GoalToolResult:
        """Demote the active goal to the back of the queue, start the next."""
        if self._queue is None:
            raise GoalError("invalid", "No goal queue is configured.")
        current = self._store.goal
        if current is None or current.status is not GoalStatus.ACTIVE:
            raise GoalError("invalid", "There is no active goal to postpone.")
        # Re-queue the current goal at the back, preserving all fields.
        await self._queue.append(_upcoming_input(current), now_ms=now_ms())
        # Clear the current goal (runtime actor: framework transition).
        changes: list[GoalChange] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            changes.append(
                GoalChange(source="model", action="clear", previous=current, goal=None)
            )
            return None, GoalAccounting()

        await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=_tool_result,
            encode=lambda r: r.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)
        # Promote the next goal.
        await self._promote_next(handover_source=current.objective, source="model")
        return self._list_with_queue()

    async def _promote_by_model(
        self, args: GoalToolArgs, *, call_id: str
    ) -> GoalToolResult:
        """Activate a queued goal now; demote current to front of queue."""
        if self._queue is None:
            raise GoalError("invalid", "No goal queue is configured.")
        if not args.goal_id:
            raise GoalError("invalid", "promote requires a goal_id.")
        if args.goal_id not in {goal.id for goal in self._queue.read()}:
            # Checked before demoting the current goal: an unknown id must not
            # silently promote whoever happens to sit at the head.
            raise GoalError(
                "invalid",
                f"No queued goal with id {args.goal_id!r}. Use list to see the queue.",
            )
        current = self._store.goal
        # If there's an active goal, demote it to the front of the queue.
        if current is not None and current.status is GoalStatus.ACTIVE:
            await self._queue.prepend(_upcoming_input(current), now_ms=now_ms())
            changes: list[GoalChange] = []

            def mutation(
                current: PublicGoal | None, accounting: GoalAccounting
            ) -> tuple[PublicGoal | None, GoalAccounting]:
                changes.append(
                    GoalChange(
                        source="model", action="clear", previous=current, goal=None
                    )
                )
                return None, GoalAccounting()

            await self._store.mutate(
                mutation,
                receipt_key=f"tool:{call_id}",
                respond=_tool_result,
                encode=lambda r: r.model_dump(mode="json"),
                decode=GoalToolResult.model_validate,
            )
            for change in changes:
                self._host.goal_changed(change)
        # Promote the requested goal to front, then pop and activate.
        await self._queue.promote_to_front(args.goal_id)
        await self._promote_next(source="model")
        return self._list_with_queue()

    async def _add_todo_by_model(
        self, args: GoalToolArgs, *, call_id: str
    ) -> GoalToolResult:
        """Add a todo to the active goal's linked list."""
        if not args.todo_title or not args.todo_title.strip():
            raise GoalError("invalid", "add_todo requires a todo_title.")

        changes: list[GoalChange] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is None:
                raise GoalError("invalid", "There is no active goal.")
            if current.status is not GoalStatus.ACTIVE:
                raise GoalError("invalid", "Todos can only be added to an active goal.")
            goal, _item = add_goal_todo(current, args.todo_title or "", now_ms=now_ms())
            changes.append(
                GoalChange(source="model", action="edit", previous=current, goal=goal)
            )
            return goal, accounting

        result = await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=_tool_result,
            encode=lambda result: result.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)
        return result

    async def _update_todo_by_model(
        self, args: GoalToolArgs, *, call_id: str
    ) -> GoalToolResult:
        """Update a todo's status on the active goal's linked list."""
        if not args.todo_id:
            raise GoalError("invalid", "update_todo requires a todo_id.")
        if not args.todo_status:
            raise GoalError("invalid", "update_todo requires a todo_status.")

        changes: list[GoalChange] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is None:
                raise GoalError("invalid", "There is no active goal.")
            goal = update_goal_todo(
                current, args.todo_id or "", args.todo_status or "", now_ms=now_ms()
            )
            changes.append(
                GoalChange(source="model", action="edit", previous=current, goal=goal)
            )
            return goal, accounting

        result = await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=_tool_result,
            encode=lambda result: result.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)
        return result

    async def replace_todos(
        self, todos: list[GoalTodoItem], *, call_id: str
    ) -> PublicGoal:
        """Replace the active goal's whole todo list (the todo tool's write).

        The same sanctioned path as the goal tool's own todo actions:
        ``store.mutate`` takes the lock and persists, the helper bumps the
        revision and ``updated_at``, and the host publishes an "edit" change.
        """
        changes: list[GoalChange] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is None:
                raise GoalError("invalid", "There is no active goal.")
            if current.status is not GoalStatus.ACTIVE:
                raise GoalError(
                    "invalid", "Todos can only be changed on an active goal."
                )
            goal = replace_goal_todos(current, todos, now_ms=now_ms())
            changes.append(
                GoalChange(source="model", action="edit", previous=current, goal=goal)
            )
            return goal, accounting

        result = await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=lambda goal: goal,
            encode=lambda goal: goal.model_dump(mode="json") if goal else None,
            decode=lambda value: PublicGoal.model_validate(value) if value else None,
        )
        for change in changes:
            self._host.goal_changed(change)
        return _required(result)

    async def _create_unified(
        self, args: GoalToolArgs, *, call_id: str, turn_id: str | None
    ) -> GoalToolResult:
        objective = args.objective or (args.objectives[0] if args.objectives else None)
        if objective is None:
            raise GoalError("invalid", "create requires an objective.")
        rest = _remaining_objectives(args)
        front = args.priority == "front"
        current = self._store.goal
        if current is not None and is_unfinished(current) and args.objectives:
            # The batch form never replaces an unfinished goal: every objective
            # queues instead (a single-objective create below still fails closed
            # as a replace attempt). fresh_context and handover apply to the
            # first queued objective.
            await self._queue_objectives(
                [objective, *rest],
                front=front,
                fresh_context=bool(args.fresh_context),
                handover=args.handover,
            )
            return self._list_with_queue()
        result = await self._create_by_model(
            CreateGoalArgs(
                objective=objective,
                token_budget=args.token_budget,
                completion_criterion=args.completion_criterion,
                verify_command=args.verify_command,
                fresh_context=args.fresh_context,
                handover=args.handover,
            ),
            call_id=call_id,
            turn_id=turn_id,
        )
        if rest:
            # The handover went to the new active goal; the rest queue plain.
            await self._queue_objectives(rest, front=front)
            return self._list_with_queue()
        return result

    async def _update_unified(
        self, args: GoalToolArgs, *, call_id: str, turn_id: str | None
    ) -> GoalToolResult:
        status = args.status
        if status is None:
            if (
                args.verify_command is not None
                or args.verify_timeout is not None
                or args.completion_criterion is not None
            ):
                raise GoalError(
                    "invalid",
                    "Changing the completion criterion, verify command or its "
                    "timeout is a dangerous mutation: ask the user to edit the "
                    "goal (for example with /goal edit).",
                )
            raise GoalError(
                "invalid", "update requires status: complete, blocked, or paused."
            )
        return await self._update_by_model(
            UpdateGoalArgs(
                status=status,
                reason=args.reason,
                expectation=args.expectation,
                goal_id=args.goal_id,
            ),
            call_id=call_id,
            turn_id=turn_id,
        )

    def _reset_verification_streak(self, goal_id: str) -> None:
        """Clear the done-gate challenge and verify failure streak (ADR 0026)."""
        self._pending_verification.pop(goal_id, None)
        self._verify_failures.pop(goal_id, None)

    async def _queue_objectives(
        self,
        objectives: list[str],
        *,
        front: bool = False,
        fresh_context: bool = False,
        handover: str | None = None,
    ) -> None:
        """Append objectives to the queue, validating each first.

        ``fresh_context`` and ``handover`` apply to the first objective only;
        further batched objectives queue with defaults.
        """
        if self._queue is None:
            raise GoalError("invalid", "No goal queue is configured.")
        first_handover = (handover or "").strip() or None
        inputs = [
            UpcomingGoalInput(
                objective=normalize_objective(objective),
                fresh_context=fresh_context if index == 0 else False,
                handover=first_handover if index == 0 else None,
            )
            for index, objective in enumerate(objectives)
        ]
        for input_ in inputs:
            if front:
                await self._queue.prepend(input_, now_ms=now_ms())
            else:
                await self._queue.append(input_, now_ms=now_ms())

    async def _set_budget_by_model(
        self, args: GoalToolArgs, *, call_id: str
    ) -> GoalToolResult:
        """Set or clear one budget field on the unfinished goal, by unit."""
        field, budget = _budget_update(
            args.unit or "tokens",
            args.value,
            max_token_budget=self._host.max_token_budget(),
        )
        changes: list[GoalChange] = []
        live: list[PublicGoal | None] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is None:
                raise GoalError("invalid", "There is no goal to update.")
            if not is_unfinished(current):
                raise GoalError(
                    "invalid", "This goal is complete; set a new goal instead."
                )
            goal = current.model_copy(
                update={
                    field: budget,
                    "revision": current.revision + 1,
                    "updated_at": now_ms(),
                }
            )
            live.append(with_running_turns(goal, accounting))
            changes.append(
                GoalChange(source="model", action="edit", previous=current, goal=goal)
            )
            return goal, accounting

        result = await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=lambda goal: _tool_result(live[-1] if live else goal),
            encode=lambda result: result.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)
        return result

    async def _create_by_model(
        self, args: CreateGoalArgs, *, call_id: str, turn_id: str | None
    ) -> GoalToolResult:
        changes: list[GoalChange] = []
        max_budget = self._host.max_token_budget()

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is not None and is_unfinished(current):
                raise GoalError(
                    "conflict",
                    "An unfinished goal already exists. Only the user can replace it: "
                    "ask them to replace the goal with the new objective. Do not mark "
                    "the existing goal complete, blocked or paused to make room.",
                )
            goal = create_goal(
                args.objective,
                token_budget=args.token_budget,
                max_budget=max_budget,
                now_ms=now_ms(),
                default_turn_budget=self._default_turn_budget,
            )
            # Apply optional done-gate fields.
            updates: dict[str, object] = {}
            if args.completion_criterion is not None:
                updates["completion_criterion"] = (
                    args.completion_criterion.strip() or None
                )
            if args.verify_command is not None:
                updates["verify_command"] = args.verify_command.strip() or None
            if args.fresh_context is not None:
                updates["fresh_context"] = args.fresh_context
            if args.handover is not None:
                updates["handover"] = args.handover.strip() or None
            if updates:
                goal = goal.model_copy(update=updates)
            changes.append(
                GoalChange(
                    source="model",
                    action="set",
                    previous=current,
                    goal=goal,
                    turn_id=turn_id,
                )
            )
            return goal, GoalAccounting()

        # A new goal has no turn charged yet: the stored goal is the live one.
        result = await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=_tool_result,
            encode=lambda result: result.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)
        return result

    async def _update_by_model(
        self, args: UpdateGoalArgs, *, call_id: str, turn_id: str | None
    ) -> GoalToolResult:
        # Done-gate: route model-initiated completion through the gate.
        if args.status == "complete":
            return await self._complete_by_model(args, call_id=call_id, turn_id=turn_id)

        # Validate reason/expectation for blocked/paused.
        if args.status == "blocked":
            if not args.reason or not args.reason.strip():
                raise GoalError(
                    "invalid",
                    "Blocking a goal requires a reason: the concrete blocker.",
                )
            if not args.expectation or not args.expectation.strip():
                raise GoalError(
                    "invalid",
                    "Blocking a goal requires an expectation: exactly what input "
                    "or change would unblock it.",
                )
        elif args.status == "paused":
            if not args.reason or not args.reason.strip():
                raise GoalError("invalid", "Pausing a goal requires a reason.")

        changes: list[GoalChange] = []
        live: list[PublicGoal | None] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is None:
                raise GoalError("invalid", "There is no goal to update.")
            if args.goal_id is not None and args.goal_id != current.goal_id:
                raise GoalError(
                    "conflict",
                    f"goal_id {args.goal_id!r} does not match the active goal "
                    f"{current.goal_id!r}: update targets the active goal only.",
                )
            goal = apply_model_status(current, args.status, now_ms=now_ms())
            # Record terminal reason/expectation.
            updates: dict[str, object] = {}
            if args.reason:
                updates["status_reason"] = GoalStatusReason.MODEL
            if args.status == "blocked" and args.expectation:
                updates["terminal_expectation"] = args.expectation.strip()
            if updates:
                goal = goal.model_copy(update=updates)
            if goal.status is not current.status:
                # ADR 0026: a status change resets the verify failure streak.
                self._reset_verification_streak(goal.goal_id)
            live.append(with_running_turns(goal, accounting))
            changes.append(
                GoalChange(
                    source="model",
                    action=_MODEL_ACTIONS[args.status],
                    previous=current,
                    goal=goal,
                )
            )
            return goal, accounting

        result = await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=lambda goal: _tool_result(live[-1] if live else goal),
            encode=lambda result: result.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)

        # Auto-unblock (P6): a justified block may spawn an investigation goal.
        if (
            args.status == "blocked"
            and args.reason
            and args.expectation
            and self._queue is not None
        ):
            blocked_goal = live[-1] if live else None
            if blocked_goal is not None and should_spawn_unblock(
                kind=blocked_goal.kind,
                auto_unblock_enabled=self._auto_unblock_enabled,
                queue_available=True,
                spawn_count=self._unblock_spawns,
                has_reason=True,
                has_expectation=True,
            ):
                await self._spawn_unblock_investigation(
                    blocked_goal, reason=args.reason, expectation=args.expectation
                )
                self._unblock_spawns += 1

        return result

    async def _spawn_unblock_investigation(
        self, blocked_goal: PublicGoal, *, reason: str, expectation: str
    ) -> None:
        """Spawn an unblocking investigation goal in front of the blocked goal.

        The blocked goal is re-queued at the front (preserving all fields),
        then an investigation goal with kind="unblock" is activated. The
        investigation's completion criterion arms the done-gate.
        """
        if self._queue is None:
            return

        # Re-queue the blocked goal at the front with a handoff note.
        handoff = build_block_handoff(reason, expectation)
        await self._queue.prepend(
            _upcoming_input(blocked_goal, handover=handoff), now_ms=now_ms()
        )

        # Clear the blocked goal (runtime actor: framework transition).
        changes: list[GoalChange] = []

        def clear_mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            changes.append(
                GoalChange(source="model", action="clear", previous=current, goal=None)
            )
            return None, GoalAccounting()

        await self._store.mutate(
            clear_mutation,
            respond=_tool_result,
            encode=lambda r: r.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)

        # Activate the investigation goal.
        investigation_objective = build_unblock_objective(
            blocked_goal.objective, reason, expectation
        )
        invest_changes: list[GoalChange] = []

        def invest_mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            goal = create_goal(
                investigation_objective,
                token_budget=None,
                max_budget=self._host.max_token_budget(),
                now_ms=now_ms(),
                default_turn_budget=self._default_turn_budget,
            )
            goal = goal.model_copy(
                update={
                    "completion_criterion": UNBLOCK_COMPLETION_CRITERION,
                    "kind": "unblock",
                }
            )
            invest_changes.append(
                GoalChange(source="model", action="set", previous=current, goal=goal)
            )
            return goal, GoalAccounting()

        await self._store.mutate(
            invest_mutation,
            respond=_tool_result,
            encode=lambda r: r.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in invest_changes:
            self._host.goal_changed(change)
        self._host.record_goal_event("vibe.goal_auto_unblock_spawned", {})

    async def _complete_by_model(
        self, args: UpdateGoalArgs, *, call_id: str, turn_id: str | None
    ) -> GoalToolResult:
        """Model-initiated completion routed through the done-gate (ADR 0026)."""
        current = self._store.goal
        if current is None:
            raise GoalError("invalid", "There is no goal to update.")
        if args.goal_id is not None and args.goal_id != current.goal_id:
            raise GoalError(
                "conflict",
                f"goal_id {args.goal_id!r} does not match the active goal "
                f"{current.goal_id!r}: update targets the active goal only.",
            )

        goal_id = current.goal_id
        # ADR 0026: verification runs unlocked, so the close must re-check that
        # the goal is unchanged before closing it.
        expected_revision = current.revision
        pending = self._pending_verification.get(goal_id, False)

        # Already in a terminal state: fall through to the idempotent close path
        # so replayed tool calls return the recorded receipt.
        if current.status is not GoalStatus.ACTIVE:
            return await self._close_goal(
                current,
                args,
                call_id=call_id,
                turn_id=turn_id,
                expected_goal_id=goal_id,
                expected_revision=expected_revision,
            )
        failures = self._verify_failures.get(goal_id, 0)

        decision = begin_completion(
            with_running_turns(current, self._store.accounting),
            actor="model",
            done_gate=self._done_gate,
            reason=args.reason,
            pending_verification=pending,
            verify_failures=failures,
            max_verify_failures=self._max_verify_failures,
        )

        if decision.error is not None:
            raise decision.error

        if decision.outcome == CompleteOutcome.NO_GOAL:
            raise GoalError("invalid", "There is no goal to update.")

        if decision.outcome == CompleteOutcome.CHALLENGED:
            # First complete intercepted: keep goal active, return challenge.
            self._pending_verification[goal_id] = True
            self._host.record_goal_event("vibe.goal_challenged", {})
            return _tool_result(
                with_running_turns(current, self._store.accounting),
                instructions=decision.challenge,
            )

        if decision.outcome == CompleteOutcome.CLOSED:
            # Ungated: close immediately via the normal path.
            return await self._close_goal(
                current,
                args,
                call_id=call_id,
                turn_id=turn_id,
                expected_goal_id=goal_id,
                expected_revision=expected_revision,
            )

        # VERIFY_FAILED sentinel: machine verification required.
        # Run the verify command unlocked, then close or reject.
        verify_command = decision.verify_command
        if (
            verify_command
            and self._verify_commands_enabled
            and self._verify_executor is not None
            and not current.verify_disabled
        ):
            outcome = await self._verify_executor.verify(
                verify_command, timeout_ms=decision.verify_timeout_ms
            )
            evidence = VerifyEvidence(
                command=verify_command,
                output=outcome.output,
                duration_ms=outcome.duration_ms,
                timeout_ms=outcome.timeout_ms,
                passed=outcome.ok,
                timed_out=outcome.timed_out,
            )
            if not outcome.ok:
                # Verification failed: increment streak, keep goal active.
                failures_now = failures + 1
                self._verify_failures[goal_id] = failures_now
                self._pending_verification[goal_id] = False
                self._host.record_goal_event(
                    "vibe.goal_verify_failed",
                    {"streak": failures_now, "timed_out": outcome.timed_out},
                )
                detail = outcome.output[-500:] if outcome.output else "no output"
                timeout_note = (
                    f" (timed out after {outcome.timeout_ms}ms)"
                    if outcome.timed_out
                    else ""
                )
                escalation = ""
                if (
                    self._max_verify_failures > 0
                    and failures_now >= self._max_verify_failures
                ):
                    # ADR 0026: failures escalate messaging, never auto-block.
                    escalation = (
                        f"\n\nThis is verification failure {failures_now} in a "
                        "row. Stop retrying this completion: fix the underlying "
                        "issue, or ask the user to re-scope the criterion or "
                        "verify command."
                    )
                raise GoalError(
                    "invalid",
                    f"Verification failed{timeout_note}: `{verify_command}` "
                    f"exited non-zero.\nOutput tail:\n{detail}\n\n"
                    "Fix the underlying issue, then call update_goal with "
                    'status "complete" again.' + escalation,
                )
            # Verification passed: clear streak and close.
            self._reset_verification_streak(goal_id)
            self._host.record_goal_event(
                "vibe.goal_verify_passed", {"duration_ms": outcome.duration_ms}
            )
            await self._run_judge_if_configured(current, args.reason or "")
            result = await self._close_goal(
                current,
                args,
                call_id=call_id,
                turn_id=turn_id,
                verify_evidence=evidence,
                expected_goal_id=goal_id,
                expected_revision=expected_revision,
            )
            return _tool_result(
                result.goal, instructions=_COMPLETION_REPORT, verification=evidence
            )

        # No verify command recorded: run judge if configured, then close.
        self._reset_verification_streak(goal_id)
        await self._run_judge_if_configured(current, args.reason or "")
        return await self._close_goal(
            current,
            args,
            call_id=call_id,
            turn_id=turn_id,
            expected_goal_id=goal_id,
            expected_revision=expected_revision,
        )

    async def _run_judge_if_configured(self, goal: PublicGoal, evidence: str) -> None:
        """Run the independent judge; raise GoalError on FAIL, fail-open on error."""
        if self._judge is None or not goal.completion_criterion:
            return

        judge_input = build_judge_input(
            goal.objective, goal.completion_criterion, evidence
        )
        try:
            verdict = await self._judge.judge(judge_input)
        except Exception:
            # Fail-open: judge errors never block completion.
            self._host.record_goal_event("vibe.goal_judge_error", {})
            return
        if not verdict.passed:
            raise GoalError(
                "invalid",
                f"Completion rejected by independent judge: {verdict.rationale}\n\n"
                "Address the judge's concern, then call update_goal with "
                'status "complete" again.',
            )

    async def _close_goal(
        self,
        current: PublicGoal,
        args: UpdateGoalArgs,
        *,
        call_id: str,
        turn_id: str | None,
        verify_evidence: VerifyEvidence | None = None,
        expected_goal_id: str,
        expected_revision: int,
    ) -> GoalToolResult:
        """Close the goal as complete, after the done-gate has approved."""
        changes: list[GoalChange] = []
        live: list[PublicGoal | None] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            if current is None:
                raise GoalError("invalid", "There is no goal to update.")
            if (
                current.goal_id != expected_goal_id
                or current.revision != expected_revision
            ):
                # ADR 0026: verification ran unlocked; close only if the goal
                # is unchanged since the gate approved it.
                raise GoalError(
                    "conflict",
                    "The goal changed while completion was in progress. "
                    "Re-check the goal's current state, then call update_goal "
                    'with status "complete" again.',
                )
            _require_current_objective(current, accounting, turn_id)
            goal = apply_model_status(current, "complete", now_ms=now_ms())
            if verify_evidence is not None:
                goal = goal.model_copy(update={"last_verify": verify_evidence})
            live.append(with_running_turns(goal, accounting))
            changes.append(
                GoalChange(
                    source="model", action="complete", previous=current, goal=goal
                )
            )
            return goal, accounting

        result = await self._store.mutate(
            mutation,
            receipt_key=f"tool:{call_id}",
            respond=lambda goal: _tool_result(
                live[-1] if live else goal, instructions=_COMPLETION_REPORT
            ),
            encode=lambda result: result.model_dump(mode="json"),
            decode=GoalToolResult.model_validate,
        )
        for change in changes:
            self._host.goal_changed(change)

        # Reset auto-unblock spawn cap on completion (P6).
        self._unblock_spawns = 0

        # Auto-promote: when a goal completes and the queue has a head,
        # promote it, preserving all fields and carrying the predecessor's
        # completion evidence as handover (ADR 0027). An armed
        # pause_after_complete promotes the successor PAUSED, not auto-started.
        if self._queue is not None and len(self._queue) > 0:
            await self._promote_next(
                handover_source=args.reason or "",
                paused=should_promote_paused(current),
                source="model",
            )

        return result

    async def _promote_next(
        self,
        *,
        handover_source: str = "",
        paused: bool = False,
        source: GoalChangeSource = "model",
    ) -> None:
        """Pop the queue head and activate it, preserving all fields (ADR 0027)."""
        if self._queue is None:
            return
        upcoming = await self._queue.pop_front()
        if upcoming is None:
            return
        handover = _combined_handover(upcoming.handover, handover_source)
        changes: list[GoalChange] = []

        def mutation(
            current: PublicGoal | None, accounting: GoalAccounting
        ) -> tuple[PublicGoal | None, GoalAccounting]:
            goal = create_goal(
                upcoming.objective,
                token_budget=upcoming.token_budget,
                max_budget=self._host.max_token_budget(),
                now_ms=now_ms(),
                goal_id=upcoming.id,
                turn_budget=upcoming.turn_budget,
                default_turn_budget=self._default_turn_budget,
            )
            goal = goal.model_copy(
                update={
                    "completion_criterion": upcoming.completion_criterion,
                    "verify_command": upcoming.verify_command,
                    "verify_timeout_ms": upcoming.verify_timeout_ms,
                    "fresh_context": upcoming.fresh_context,
                    "handover": handover,
                    "name": upcoming.name,
                    "cost_budget_usd": upcoming.cost_budget_usd,
                    "verify_disabled": upcoming.verify_disabled,
                    "pause_after_complete": upcoming.pause_after_complete,
                    "kind": upcoming.kind,
                    "wall_clock_budget_ms": upcoming.wall_clock_budget_ms,
                    "tokens_used": upcoming.tokens_used,
                    "time_used_seconds": upcoming.time_used_seconds,
                    "turns_used": upcoming.turns_used,
                }
            )
            if paused:
                goal = goal.model_copy(
                    update={
                        "status": GoalStatus.PAUSED,
                        "status_reason": GoalStatusReason.USER,
                    }
                )
            changes.append(
                GoalChange(
                    source=source, action="promoted", previous=current, goal=goal
                )
            )
            return goal, GoalAccounting()

        try:
            await self._store.mutate(
                mutation,
                respond=_tool_result,
                encode=lambda result: result.model_dump(mode="json"),
                decode=GoalToolResult.model_validate,
            )
        except (GoalError, GoalStoreError):
            # The head was popped before the goal was stored: put it back so a
            # failed promotion never loses the queued goal.
            await self._queue.restore(upcoming)
            raise
        for change in changes:
            self._host.goal_changed(change)
        self._host.record_goal_event(
            "vibe.goal_queue_promoted", {"queue_depth": len(self._queue)}
        )

    def _require_available(self, session_id: str) -> None:
        self._host.require_session(session_id)
        if not self._host.goals_available():
            raise SessionBackendError(
                ProtocolErrorCode.NOT_IMPLEMENTED, "Goals need an interactive session."
            )


_MODEL_ACTIONS: dict[
    ModelGoalStatus, Literal["complete", "block", "pause", "resume"]
] = {"active": "resume", "complete": "complete", "blocked": "block", "paused": "pause"}


def _user_action(
    previous: PublicGoal | None, goal: PublicGoal
) -> Literal["set", "edit", "pause", "resume"]:
    if previous is None or previous.goal_id != goal.goal_id:
        return "set"
    if goal.status is GoalStatus.PAUSED and previous.status is not GoalStatus.PAUSED:
        return "pause"
    if goal.status is GoalStatus.ACTIVE and previous.status is not GoalStatus.ACTIVE:
        return "resume"
    return "edit"


def _require_current_objective(
    goal: PublicGoal, accounting: GoalAccounting, turn_id: str | None
) -> None:
    """Refuse a completion from a turn that worked on an older objective.

    The user may edit the objective while a turn runs; the model only reads
    the edit before its next turn, so it would check the wrong requirements.
    """
    bound = accounting.turns.get(turn_id) if turn_id is not None else None
    if (
        bound is None
        or bound.goal_id != goal.goal_id
        or bound.objective_revision >= goal.objective_revision
    ):
        return
    raise GoalError(
        "conflict",
        "The user changed the goal objective while you worked (now revision "
        f"{goal.objective_revision}), so the goal is not complete yet. Check "
        "every requirement of the new objective, then call update_goal again:\n"
        f"<goal_objective>\n{escape(goal.objective, quote=False)}\n"
        "</goal_objective>",
    )


def _tool_result(
    goal: PublicGoal | None,
    *,
    instructions: str | None = None,
    verification: VerifyEvidence | None = None,
) -> GoalToolResult:
    remaining = (
        None
        if goal is None or goal.token_budget is None
        else max(0, goal.token_budget - goal.tokens_used)
    )
    return GoalToolResult(
        goal=None if goal is None else GoalToolGoal.of(goal),
        remaining_tokens=remaining,
        instructions=instructions,
        verification=verification,
    )


def _required(goal: PublicGoal | None) -> PublicGoal:
    assert goal is not None, "goal/set always leaves a goal"
    return goal


def _receipt_key(method: str, idempotency_key: str | None) -> str | None:
    return None if idempotency_key is None else f"{method}:{idempotency_key}"
