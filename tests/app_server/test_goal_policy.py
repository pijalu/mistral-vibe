"""Tests for the deterministic per-call goal gating (ADR 0030)."""

from __future__ import annotations

from typing import Any

import pytest

from vibe.app_server._goal_policy import (
    GoalToolPolicy,
    classify_goal_call,
    goal_call_decision,
)
from vibe.core.config.models import GoalsConfig

pytest.importorskip("mistralai_vibe_local_harness.vibe")

from mistralai_vibe_local_harness.vibe import (  # pyright: ignore[reportMissingImports]
    ToolPolicyAllow,
    ToolPolicyAskUser,
    ToolPolicyCall,
    ToolPolicyDeny,
    ToolPolicyFacts,
    ToolPolicyRules,
)


class TestClassifyGoalCall:
    def test_non_goal_tools_are_not_classified(self) -> None:
        assert classify_goal_call("vibe.todo", {}) is None
        assert classify_goal_call("todo", {}) is None
        assert classify_goal_call("file_system.bash", {}) is None

    def test_get_goal_is_ungated(self) -> None:
        assert classify_goal_call("vibe.get_goal", {}) == "ungated"

    def test_standalone_create_starts_goal_work(self) -> None:
        assert classify_goal_call("vibe.create_goal", {"objective": "A"}) == "start"

    def test_standalone_update_resume_starts_goal_work(self) -> None:
        args = {"status": "active", "reason": "r"}
        assert classify_goal_call("vibe.update_goal", args) == "start"

    def test_standalone_update_complete_is_ungated(self) -> None:
        args = {"status": "complete", "reason": "r"}
        assert classify_goal_call("vibe.update_goal", args) == "ungated"

    def test_unified_cancel_is_dangerous(self) -> None:
        assert classify_goal_call("vibe.goal", {"action": "cancel"}) == "dangerous"

    def test_unified_create_starts_goal_work(self) -> None:
        assert classify_goal_call("vibe.goal", {"objective": "A"}) == "start"
        assert classify_goal_call("vibe.goal", {"objectives": ["A", "B"]}) == "start"

    def test_unified_create_with_replace_is_dangerous(self) -> None:
        args = {"action": "create", "objective": "A", "replace": True}
        assert classify_goal_call("vibe.goal", args) == "dangerous"

    def test_unified_resume_starts_goal_work(self) -> None:
        assert classify_goal_call("vibe.goal", {"status": "active"}) == "start"

    def test_unified_complete_pause_block_are_ungated(self) -> None:
        for status in ("complete", "paused", "blocked"):
            args = {"status": status, "reason": "r"}
            if status == "blocked":
                args["expectation"] = "e"
            assert classify_goal_call("vibe.goal", args) == "ungated"

    def test_verify_and_criterion_edits_are_dangerous(self) -> None:
        assert (
            classify_goal_call("vibe.goal", {"verify_command": "make test"})
            == "dangerous"
        )
        args = {"action": "update", "completion_criterion": "done"}
        assert classify_goal_call("vibe.goal", args) == "dangerous"

    def test_promote_and_postpone_start_goal_work(self) -> None:
        assert (
            classify_goal_call("vibe.goal", {"action": "promote", "goal_id": "g"})
            == "start"
        )
        assert classify_goal_call("vibe.goal", {"action": "postpone"}) == "start"

    def test_reads_budgets_todos_reorder_are_ungated(self) -> None:
        assert classify_goal_call("vibe.goal", {"action": "get"}) == "ungated"
        assert classify_goal_call("vibe.goal", {"action": "list"}) == "ungated"
        assert (
            classify_goal_call("vibe.goal", {"value": 5, "unit": "tokens"}) == "ungated"
        )
        assert classify_goal_call("vibe.goal", {"todo_title": "t"}) == "ungated"
        args = {"goal_id": "g", "direction": "up"}
        assert classify_goal_call("vibe.goal", args) == "ungated"

    def test_inferred_actions_classify_like_explicit_ones(self) -> None:
        assert classify_goal_call("vibe.goal", {"objective": "A"}) == "start"
        assert classify_goal_call("vibe.goal", {"status": "complete"}) == "ungated"

    def test_unparseable_arguments_fail_closed(self) -> None:
        args = {"action": "cancel", "bogus": 1}
        assert classify_goal_call("vibe.goal", args) == "dangerous"


class TestGoalCallDecision:
    def test_ungated_is_always_allowed(self) -> None:
        for autonomy in ("off", "ask", "auto"):
            assert goal_call_decision("ungated", autonomy, can_ask_user=True) == "allow"
            assert (
                goal_call_decision("ungated", autonomy, can_ask_user=False) == "allow"
            )

    def test_dangerous_asks_or_fails_closed(self) -> None:
        assert goal_call_decision("dangerous", "auto", can_ask_user=True) == "ask"
        assert goal_call_decision("dangerous", "ask", can_ask_user=True) == "ask"
        assert goal_call_decision("dangerous", "off", can_ask_user=True) == "ask"
        assert goal_call_decision("dangerous", "auto", can_ask_user=False) == "deny"

    def test_start_follows_autonomy(self) -> None:
        assert goal_call_decision("start", "off", can_ask_user=True) == "deny"
        assert goal_call_decision("start", "auto", can_ask_user=True) == "allow"
        assert goal_call_decision("start", "ask", can_ask_user=True) == "ask"
        assert goal_call_decision("start", "ask", can_ask_user=False) == "deny"
        assert goal_call_decision("start", "auto", can_ask_user=False) == "allow"


def _call(
    tool_name: str, arguments: dict[str, Any], can_ask_user: bool = True
) -> ToolPolicyCall:
    return ToolPolicyCall(
        session_id="s1",
        turn_id="t1",
        call_id="c1",
        tool_name=tool_name,
        arguments=arguments,
        can_ask_user=can_ask_user,
    )


def _rules() -> ToolPolicyRules:
    return ToolPolicyRules(
        allowed_by=None,
        shell_write_paths=(),
        unplaced_shell_writes=(),
        writable_roots=(),
        project_roots=(),
    )


def _facts() -> ToolPolicyFacts:
    return ToolPolicyFacts(last_user_message=None, answers_since_user_message=())


class _FakeInnerPolicy:
    """Stands in for Smart Approve's LocalToolPolicy."""

    def __init__(self) -> None:
        self.decided: list[str] = []

    async def decide(
        self, call: ToolPolicyCall, rules: ToolPolicyRules, facts: ToolPolicyFacts
    ) -> ToolPolicyAllow:
        self.decided.append(call.tool_name)
        return ToolPolicyAllow(note="inner")

    async def settled(self, call: ToolPolicyCall, settlement: Any) -> None:
        return None


class TestGoalToolPolicy:
    @pytest.mark.asyncio
    async def test_dangerous_goal_calls_ask(self) -> None:
        policy = GoalToolPolicy(None, goals_config=lambda: GoalsConfig())
        decision = await policy.decide(
            _call("vibe.goal", {"action": "cancel"}), _rules(), _facts()
        )
        assert isinstance(decision, ToolPolicyAskUser)

    @pytest.mark.asyncio
    async def test_dangerous_goal_calls_fail_closed_headless(self) -> None:
        policy = GoalToolPolicy(None, goals_config=lambda: GoalsConfig())
        call = _call("vibe.goal", {"action": "cancel"}, can_ask_user=False)
        decision = await policy.decide(call, _rules(), _facts())
        assert isinstance(decision, ToolPolicyDeny)

    @pytest.mark.asyncio
    async def test_start_calls_follow_autonomy(self) -> None:
        ask = GoalToolPolicy(None, goals_config=lambda: GoalsConfig(autonomy="ask"))
        decision = await ask.decide(
            _call("vibe.goal", {"objective": "A"}), _rules(), _facts()
        )
        assert isinstance(decision, ToolPolicyAskUser)

        auto = GoalToolPolicy(None, goals_config=lambda: GoalsConfig(autonomy="auto"))
        decision = await auto.decide(
            _call("vibe.goal", {"objective": "A"}), _rules(), _facts()
        )
        assert isinstance(decision, ToolPolicyAllow)

        off = GoalToolPolicy(None, goals_config=lambda: GoalsConfig(autonomy="off"))
        decision = await off.decide(
            _call("vibe.goal", {"objective": "A"}), _rules(), _facts()
        )
        assert isinstance(decision, ToolPolicyDeny)

    @pytest.mark.asyncio
    async def test_ungated_goal_calls_are_allowed(self) -> None:
        policy = GoalToolPolicy(None, goals_config=lambda: GoalsConfig(autonomy="off"))
        decision = await policy.decide(
            _call("vibe.goal", {"action": "get"}), _rules(), _facts()
        )
        assert isinstance(decision, ToolPolicyAllow)
        decision = await policy.decide(
            _call("vibe.goal", {"status": "complete", "reason": "r"}),
            _rules(),
            _facts(),
        )
        assert isinstance(decision, ToolPolicyAllow)

    @pytest.mark.asyncio
    async def test_non_goal_calls_delegate_to_the_inner_policy(self) -> None:
        inner = _FakeInnerPolicy()
        policy = GoalToolPolicy(inner, goals_config=lambda: GoalsConfig())  # pyright: ignore[reportArgumentType]
        decision = await policy.decide(
            _call("vibe.todo", {"action": "read"}), _rules(), _facts()
        )
        assert isinstance(decision, ToolPolicyAllow)
        assert decision.note == "inner"
        assert inner.decided == ["vibe.todo"]

    @pytest.mark.asyncio
    async def test_non_goal_calls_without_inner_policy_ask(self) -> None:
        policy = GoalToolPolicy(None, goals_config=lambda: GoalsConfig())
        decision = await policy.decide(
            _call("vibe.todo", {"action": "read"}), _rules(), _facts()
        )
        assert isinstance(decision, ToolPolicyAskUser)
