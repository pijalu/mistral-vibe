"""Tests for the independent judge and pause-after-complete."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vibe.app_server._goal_judge import (
    JudgeInput,
    JudgeVerdict,
    build_judge_input,
    parse_judge_verdict,
)
from vibe.app_server._goal_state import (
    create_goal,
    set_pause_after_complete,
    should_promote_paused,
)
from vibe.app_server.models import PublicGoal


def _goal(**overrides: object) -> PublicGoal:
    goal = create_goal("Test objective", token_budget=None, max_budget=None, now_ms=0)
    return goal.model_copy(update=overrides)


# --- Pause-after-complete ---


def test_pause_after_complete_default_off() -> None:
    goal = _goal()
    assert not should_promote_paused(goal)


def test_set_pause_after_complete_arms() -> None:
    goal = _goal()
    goal = set_pause_after_complete(goal, True, now_ms=1)
    assert should_promote_paused(goal)
    assert goal.pause_after_complete is True


def test_set_pause_after_complete_disarms() -> None:
    goal = _goal(pause_after_complete=True)
    goal = set_pause_after_complete(goal, False, now_ms=1)
    assert not should_promote_paused(goal)


def test_set_pause_after_complete_bumps_revision() -> None:
    goal = _goal()
    updated = set_pause_after_complete(goal, True, now_ms=1)
    assert updated.revision == goal.revision + 1


# --- Judge verdict parsing ---


def test_parse_verdict_pass() -> None:
    verdict = parse_judge_verdict("VERDICT: PASS\nThe evidence is sufficient.")
    assert verdict.passed is True
    assert "sufficient" in verdict.rationale


def test_parse_verdict_fail() -> None:
    verdict = parse_judge_verdict("VERDICT: FAIL\nNo concrete proof provided.")
    assert verdict.passed is False
    assert "proof" in verdict.rationale


def test_parse_verdict_case_insensitive() -> None:
    verdict = parse_judge_verdict("verdict: pass\nLooks good.")
    assert verdict.passed is True


def test_parse_verdict_missing_verdict_raises() -> None:
    with pytest.raises(ValueError, match="VERDICT"):
        parse_judge_verdict("This looks complete to me.")


def test_parse_verdict_empty_raises() -> None:
    with pytest.raises(ValueError):
        parse_judge_verdict("")


# --- Judge input building ---


def test_build_judge_input_caps_evidence() -> None:
    long_evidence = "x" * 20_000
    input = build_judge_input("obj", "criterion", long_evidence)
    assert len(input.evidence) <= 8_000


def test_build_judge_input_caps_objective() -> None:
    long_objective = "x" * 10_000
    input = build_judge_input(long_objective, "criterion", "evidence")
    assert len(input.objective) <= 4_000


def test_build_judge_input_preserves_short_text() -> None:
    input = build_judge_input("Short obj", "Short crit", "Short evidence")
    assert input.objective == "Short obj"
    assert input.completion_criterion == "Short crit"
    assert input.evidence == "Short evidence"


# --- Judge wiring in completion service ---


class _FakeJudge:
    def __init__(self, passed: bool, rationale: str = "Looks good.") -> None:
        self._passed = passed
        self._rationale = rationale

    async def judge(self, input: JudgeInput) -> JudgeVerdict:
        return JudgeVerdict(passed=self._passed, rationale=self._rationale)


class _FailingJudge:
    async def judge(self, input: JudgeInput) -> JudgeVerdict:
        raise RuntimeError("Judge model unavailable")


@pytest.mark.asyncio
async def test_run_judge_if_configured_pass(tmp_path: Path) -> None:

    from vibe.app_server._goal import GoalController
    from vibe.app_server._goal_store import UnifiedGoalStore

    store = UnifiedGoalStore(
        Path(str(tmp_path)) / "goal.json", persistent=lambda: False
    )

    class _Host:
        def require_session(self, session_id: str) -> None: ...
        def goals_available(self) -> bool:
            return True

        def max_token_budget(self) -> int | None:
            return None

        def cost_budget_available(self) -> bool:
            return False

        def goal_changed(self, change: object) -> None: ...

        def record_goal_event(self, name: str, properties: dict[str, Any]) -> None: ...

    controller = GoalController(_Host(), store, judge=_FakeJudge(passed=True))
    goal = _goal(completion_criterion="Tests pass")
    # Should not raise.
    await controller._run_judge_if_configured(goal, "All tests passed")


@pytest.mark.asyncio
async def test_run_judge_if_configured_fail_raises(tmp_path: Path) -> None:

    from vibe.app_server._goal import GoalController
    from vibe.app_server._goal_state import GoalError
    from vibe.app_server._goal_store import UnifiedGoalStore

    store = UnifiedGoalStore(
        Path(str(tmp_path)) / "goal.json", persistent=lambda: False
    )

    class _Host:
        def require_session(self, session_id: str) -> None: ...
        def goals_available(self) -> bool:
            return True

        def max_token_budget(self) -> int | None:
            return None

        def cost_budget_available(self) -> bool:
            return False

        def goal_changed(self, change: object) -> None: ...

        def record_goal_event(self, name: str, properties: dict[str, Any]) -> None: ...

    controller = GoalController(
        _Host(), store, judge=_FakeJudge(passed=False, rationale="No concrete proof")
    )
    goal = _goal(completion_criterion="Tests pass")
    with pytest.raises(GoalError, match="judge"):
        await controller._run_judge_if_configured(goal, "Claimed done")


@pytest.mark.asyncio
async def test_run_judge_fail_open_on_error(tmp_path: Path) -> None:

    from vibe.app_server._goal import GoalController
    from vibe.app_server._goal_store import UnifiedGoalStore

    store = UnifiedGoalStore(
        Path(str(tmp_path)) / "goal.json", persistent=lambda: False
    )

    class _Host:
        def require_session(self, session_id: str) -> None: ...
        def goals_available(self) -> bool:
            return True

        def max_token_budget(self) -> int | None:
            return None

        def cost_budget_available(self) -> bool:
            return False

        def goal_changed(self, change: object) -> None: ...

        def record_goal_event(self, name: str, properties: dict[str, Any]) -> None: ...

    controller = GoalController(_Host(), store, judge=_FailingJudge())
    goal = _goal(completion_criterion="Tests pass")
    # Should NOT raise — fail-open.
    await controller._run_judge_if_configured(goal, "Evidence")


@pytest.mark.asyncio
async def test_run_judge_no_judge_configured(tmp_path: Path) -> None:

    from vibe.app_server._goal import GoalController
    from vibe.app_server._goal_store import UnifiedGoalStore

    store = UnifiedGoalStore(
        Path(str(tmp_path)) / "goal.json", persistent=lambda: False
    )

    class _Host:
        def require_session(self, session_id: str) -> None: ...
        def goals_available(self) -> bool:
            return True

        def max_token_budget(self) -> int | None:
            return None

        def cost_budget_available(self) -> bool:
            return False

        def goal_changed(self, change: object) -> None: ...

        def record_goal_event(self, name: str, properties: dict[str, Any]) -> None: ...

    controller = GoalController(_Host(), store)
    goal = _goal(completion_criterion="Tests pass")
    # Should NOT raise — no judge configured.
    await controller._run_judge_if_configured(goal, "Evidence")


@pytest.mark.asyncio
async def test_run_judge_skips_without_criterion(tmp_path: Path) -> None:

    from vibe.app_server._goal import GoalController
    from vibe.app_server._goal_store import UnifiedGoalStore

    store = UnifiedGoalStore(
        Path(str(tmp_path)) / "goal.json", persistent=lambda: False
    )

    class _Host:
        def require_session(self, session_id: str) -> None: ...
        def goals_available(self) -> bool:
            return True

        def max_token_budget(self) -> int | None:
            return None

        def cost_budget_available(self) -> bool:
            return False

        def goal_changed(self, change: object) -> None: ...

        def record_goal_event(self, name: str, properties: dict[str, Any]) -> None: ...

    controller = GoalController(
        _Host(), store, judge=_FakeJudge(passed=False, rationale="Should not run")
    )
    goal = _goal()  # No completion_criterion.
    # Should NOT raise — judge skipped when no criterion.
    await controller._run_judge_if_configured(goal, "Evidence")


# --- Fresh context building blocks ---


def test_should_use_fresh_context_default() -> None:
    from vibe.app_server._goal_engine import should_use_fresh_context

    goal = _goal()
    assert should_use_fresh_context(goal) is False


def test_should_use_fresh_context_enabled() -> None:
    from vibe.app_server._goal_engine import should_use_fresh_context

    goal = _goal(fresh_context=True)
    assert should_use_fresh_context(goal) is True


def test_should_use_fresh_context_disabled() -> None:
    from vibe.app_server._goal_engine import should_use_fresh_context

    goal = _goal(fresh_context=False)
    assert should_use_fresh_context(goal) is False


def test_build_fresh_context_message_contains_objective() -> None:
    from vibe.app_server._goal_engine import build_fresh_context_message

    goal = _goal(objective="Fix the bug", fresh_context=True)
    msg = build_fresh_context_message(goal)
    assert "Fix the bug" in msg
    assert "fresh context" in msg.lower()
    assert "<untrusted_objective>" in msg


def test_build_fresh_context_message_includes_handover() -> None:
    from vibe.app_server._goal_engine import build_fresh_context_message

    goal = _goal(handover="Previous goal completed X", fresh_context=True)
    msg = build_fresh_context_message(goal)
    assert "Previous goal completed X" in msg
    assert "<untrusted_handover>" in msg


def test_build_fresh_context_message_escapes_html() -> None:
    from vibe.app_server._goal_engine import build_fresh_context_message

    goal = _goal(objective="Fix <script>alert()</script>", fresh_context=True)
    msg = build_fresh_context_message(goal)
    assert "<script>" not in msg
    assert "&lt;script&gt;" in msg
