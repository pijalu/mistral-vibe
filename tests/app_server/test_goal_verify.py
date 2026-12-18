"""Tests for the verify command executor."""

from __future__ import annotations

import pytest

from vibe.app_server._goal_verify import VerifyCommandExecutor, parse_verify_timeout


@pytest.mark.asyncio
async def test_verify_passing_command() -> None:
    executor = VerifyCommandExecutor()
    outcome = await executor.verify("exit 0")
    assert outcome.ok
    assert not outcome.timed_out


@pytest.mark.asyncio
async def test_verify_failing_command() -> None:
    executor = VerifyCommandExecutor()
    outcome = await executor.verify("exit 1")
    assert not outcome.ok
    assert not outcome.timed_out


@pytest.mark.asyncio
async def test_verify_captures_output() -> None:
    executor = VerifyCommandExecutor()
    outcome = await executor.verify("echo hello-world")
    assert "hello-world" in outcome.output


@pytest.mark.asyncio
async def test_verify_timeout() -> None:
    executor = VerifyCommandExecutor(default_timeout_ms=200)
    outcome = await executor.verify("sleep 5")
    assert not outcome.ok
    assert outcome.timed_out


@pytest.mark.asyncio
async def test_verify_custom_timeout() -> None:
    executor = VerifyCommandExecutor()
    outcome = await executor.verify("sleep 5", timeout_ms=200)
    assert outcome.timed_out
    assert outcome.timeout_ms == 200


@pytest.mark.asyncio
async def test_verify_sanitizes_ansi() -> None:
    executor = VerifyCommandExecutor()
    outcome = await executor.verify("printf '\033[31mred\033[0m'")
    assert "\x1b" not in outcome.output
    assert "red" in outcome.output


def test_parse_timeout_ms_suffix() -> None:
    assert parse_verify_timeout("500ms") == 500


def test_parse_timeout_case_insensitive() -> None:
    assert parse_verify_timeout("5M") == 300_000
