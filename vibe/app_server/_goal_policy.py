"""Deterministic per-call gating of model goal tooling (ADR 0025, ADR 0030).

Goal tools run in the runtime's ``classify`` mode, so every call is decided
per call by the Host's bound ``ToolPolicy`` (direct path) or by the Session
API resolver (``_unified_permissions._decide_provided``). Both read the rules
here so every surface gates identically:

- Dangerous mutations (cancel, replace, verify/criterion edits) always ask
  the user; with no responder they fail closed.
- Starting goal work (create, resume, promote, postpone, queue) follows
  ``goals.autonomy``: off denies, auto allows, ask asks the user.
- Everything else (get, list, complete, pause, block, budgets, todos,
  reorder) is ungated.

The controller keeps its own fail-closed errors as a backstop for calls that
bypass the policy (direct ``run_tool`` invocations, tests).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from vibe.app_server._goal import (
    CREATE_GOAL_TOOL_NAME,
    GET_GOAL_TOOL_NAME,
    GOAL_TOOL_NAMES,
    UPDATE_GOAL_TOOL_NAME,
    GoalToolArgs,
    infer_goal_action,
)
from vibe.core.config.models import GoalsConfig

if TYPE_CHECKING:
    from mistralai_vibe_local_harness.session_protocol import (
        JsonObject,  # pyright: ignore[reportMissingImports]
    )
    from mistralai_vibe_local_harness.vibe import (  # pyright: ignore[reportMissingImports]
        ToolPolicy,
        ToolPolicyCall,
        ToolPolicyDecision,
        ToolPolicyFacts,
        ToolPolicyRules,
        ToolPolicySettlement,
    )

__all__ = [
    "GoalCallKind",
    "GoalToolPolicy",
    "classify_goal_call",
    "goal_call_decision",
    "goal_deny_reason",
]

type GoalCallKind = Literal["ungated", "start", "dangerous"]

_START_ACTIONS = frozenset({"create", "promote", "postpone"})
_DANGEROUS_UPDATE_FIELDS = ("verify_command", "completion_criterion", "verify_timeout")


def _tool_name(route: str) -> str:
    """The bare tool name of a ``group.tool`` route."""
    return route.rpartition(".")[2]


def classify_goal_call(
    tool_name: str, arguments: Mapping[str, Any]
) -> GoalCallKind | None:
    """The gate kind of one call, or None when it is not a goal tool call.

    Unparseable arguments classify as dangerous: the call fails closed at
    the gate instead of slipping a gated operation past the rules.
    """
    name = _tool_name(tool_name)
    if name not in GOAL_TOOL_NAMES:
        return None
    if name == GET_GOAL_TOOL_NAME:
        return "ungated"
    try:
        args = GoalToolArgs.model_validate(dict(arguments))
    except ValidationError:
        return "dangerous"
    kind: GoalCallKind = "ungated"
    if name == CREATE_GOAL_TOOL_NAME:
        # The standalone create only starts goal work; a replace attempt is
        # refused by the controller's own backstop.
        kind = "start"
    elif name == UPDATE_GOAL_TOOL_NAME:
        kind = _classify_update(args)
    else:
        action = args.action or infer_goal_action(args)
        if action == "cancel":
            kind = "dangerous"
        elif action == "create":
            kind = "dangerous" if args.replace else "start"
        elif action == "update":
            kind = _classify_update(args)
        elif action in _START_ACTIONS:
            kind = "start"
    return kind


def _classify_update(args: GoalToolArgs) -> GoalCallKind:
    """The gate kind of a status update: resume starts work, verify/criterion
    edits are dangerous, the other transitions are ungated.
    """
    if args.status == "active":
        return "start"
    if any(getattr(args, field) is not None for field in _DANGEROUS_UPDATE_FIELDS):
        return "dangerous"
    return "ungated"


def goal_call_decision(
    kind: GoalCallKind, autonomy: str, *, can_ask_user: bool
) -> Literal["allow", "ask", "deny"]:
    """The gate decision for a classified goal call."""
    if kind == "ungated":
        return "allow"
    if kind == "dangerous":
        return "ask" if can_ask_user else "deny"
    if autonomy == "off":
        return "deny"
    if autonomy == "auto":
        return "allow"
    return "ask" if can_ask_user else "deny"


def goal_deny_reason(kind: GoalCallKind, autonomy: str, can_ask_user: bool) -> str:
    if kind == "start" and autonomy == "off":
        return (
            'Goal tooling autonomy is off (goals.autonomy = "off"): the model '
            "cannot start goal work. The user can set a goal with /goal."
        )
    if not can_ask_user:
        return (
            "This goal operation requires user approval, but no interactive "
            "user is available. Report this to the user — do not retry."
        )
    return "This goal operation requires user approval."


class GoalToolPolicy:
    """The local runtime's ``ToolPolicy`` with deterministic goal gating.

    Goal tool calls are decided by the rules above; every other call delegates
    to the wrapped policy (Smart Approve's ``LocalToolPolicy``) when one is
    bound, and asks the user otherwise — the runtime's own fail-closed default
    for a ``classify``-mode call no policy decided.
    """

    def __init__(
        self, inner: ToolPolicy | None, *, goals_config: Callable[[], GoalsConfig]
    ) -> None:
        self._inner = inner
        self._goals_config = goals_config

    @property
    def inner(self) -> ToolPolicy | None:
        """The wrapped Smart Approve policy, when one is bound."""
        return self._inner

    async def decide(
        self, call: ToolPolicyCall, rules: ToolPolicyRules, facts: ToolPolicyFacts
    ) -> ToolPolicyDecision:
        from mistralai_vibe_local_harness.vibe import (  # pyright: ignore[reportMissingImports]
            ToolPolicyAllow,
            ToolPolicyAskUser,
            ToolPolicyDeny,
        )

        kind = classify_goal_call(call.tool_name, call.arguments)
        if kind is None:
            if self._inner is not None:
                return await self._inner.decide(call, rules, facts)
            return ToolPolicyAskUser(
                reason="No tool policy decided this call.", approved_note=None
            )
        autonomy = self._goals_config().autonomy
        decision = goal_call_decision(kind, autonomy, can_ask_user=call.can_ask_user)
        if decision == "allow":
            return ToolPolicyAllow(note=None)
        if decision == "deny":
            return ToolPolicyDeny(
                reason=goal_deny_reason(kind, autonomy, call.can_ask_user)
            )
        operation = "goal operation"
        return ToolPolicyAskUser(
            reason=(
                f"The model wants to run a gated {operation} "
                f"({kind} goal call: {call.tool_name})."
            ),
            approved_note="Approved: goal operation allowed.",
        )

    async def settled(
        self, call: ToolPolicyCall, settlement: ToolPolicySettlement
    ) -> JsonObject | None:
        if self._inner is not None:
            return await self._inner.settled(call, settlement)
        return None
