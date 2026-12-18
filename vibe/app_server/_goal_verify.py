"""Verify command executor for goal completion (ADR 0026).

Runs a goal's recorded verify command through the system shell, bounded by a
configurable timeout. Exit 0 passes; non-zero or timeout rejects. Output is
ANSI-sanitized and capped. The executor runs without holding the goal lock.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
import re
import shutil

__all__ = [
    "DEFAULT_VERIFY_TIMEOUT_MS",
    "MAX_VERIFY_OUTPUT_CHARS",
    "MAX_VERIFY_TIMEOUT_MS",
    "VerifyCommandExecutor",
    "VerifyOutcome",
    "parse_verify_timeout",
]

DEFAULT_VERIFY_TIMEOUT_MS = 120_000  # 2 minutes
MAX_VERIFY_TIMEOUT_MS = 3_600_000  # 1 hour
MAX_VERIFY_OUTPUT_CHARS = 4096

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]|\x1b\][^\x07]*\x07")


@dataclass(frozen=True, slots=True)
class VerifyOutcome:
    """The result of one verify-command execution."""

    output: str
    ok: bool
    duration_ms: int
    timeout_ms: int
    timed_out: bool = False


def _sanitize_output(text: str) -> str:
    """Strip ANSI escape sequences and cap length."""
    cleaned = _ANSI_RE.sub("", text)
    if len(cleaned) > MAX_VERIFY_OUTPUT_CHARS:
        half = MAX_VERIFY_OUTPUT_CHARS // 2
        cleaned = (
            cleaned[:half]
            + f"\n[... {len(cleaned) - MAX_VERIFY_OUTPUT_CHARS} chars truncated ...]\n"
            + cleaned[-half:]
        )
    return cleaned


def parse_verify_timeout(value: str) -> int:
    """Parse a timeout string like "20m", "1h", "30s" into milliseconds.

    Raises ValueError for invalid or out-of-range values.
    """
    value = value.strip().lower()
    if not value:
        raise ValueError("Timeout cannot be empty.")
    units = {"ms": 1, "s": 1_000, "m": 60_000, "h": 3_600_000}
    for suffix, multiplier in units.items():
        if value.endswith(suffix):
            number = value[: -len(suffix)]
            try:
                ms = int(float(number) * multiplier)
            except ValueError:
                raise ValueError(f"Invalid timeout number: {number!r}") from None
            if ms <= 0:
                raise ValueError("Timeout must be positive.")
            if ms > MAX_VERIFY_TIMEOUT_MS:
                raise ValueError(
                    f"Timeout cannot exceed {MAX_VERIFY_TIMEOUT_MS}ms (1h)."
                )
            return ms
    # Bare number = seconds.
    try:
        ms = int(float(value) * 1_000)
    except ValueError:
        raise ValueError(f"Invalid timeout: {value!r}") from None
    if ms <= 0:
        raise ValueError("Timeout must be positive.")
    if ms > MAX_VERIFY_TIMEOUT_MS:
        raise ValueError(f"Timeout cannot exceed {MAX_VERIFY_TIMEOUT_MS}ms (1h).")
    return ms


class VerifyCommandExecutor:
    """Executes verify commands via the system shell with a timeout bound."""

    def __init__(self, default_timeout_ms: int = DEFAULT_VERIFY_TIMEOUT_MS) -> None:
        self._default_timeout_ms = min(
            max(default_timeout_ms, 1), MAX_VERIFY_TIMEOUT_MS
        )

    def set_default_timeout(self, timeout_ms: int) -> None:
        self._default_timeout_ms = min(max(timeout_ms, 1), MAX_VERIFY_TIMEOUT_MS)

    async def verify(
        self, command: str, *, timeout_ms: int = 0, cwd: str | None = None
    ) -> VerifyOutcome:
        """Run the command; exit 0 within the bound passes."""
        bound = timeout_ms if timeout_ms > 0 else self._default_timeout_ms
        bound = min(bound, MAX_VERIFY_TIMEOUT_MS)
        shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
        loop = asyncio.get_running_loop()
        start = loop.time()
        try:
            proc = await asyncio.create_subprocess_exec(
                shell,
                "-c",
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=cwd,
            )
            try:
                stdout, _ = await asyncio.wait_for(
                    proc.communicate(), timeout=bound / 1_000
                )
                timed_out = False
            except TimeoutError:
                proc.kill()
                await proc.wait()
                stdout = b""
                timed_out = True
        except OSError as exc:
            duration_ms = int((loop.time() - start) * 1_000)
            return VerifyOutcome(
                output=f"Failed to execute: {exc}",
                ok=False,
                duration_ms=duration_ms,
                timeout_ms=bound,
            )
        duration_ms = int((loop.time() - start) * 1_000)
        output = _sanitize_output(stdout.decode("utf-8", errors="replace"))
        if timed_out:
            return VerifyOutcome(
                output=output or f"Command timed out after {bound}ms.",
                ok=False,
                duration_ms=duration_ms,
                timeout_ms=bound,
                timed_out=True,
            )
        return VerifyOutcome(
            output=output,
            ok=proc.returncode == 0,
            duration_ms=duration_ms,
            timeout_ms=bound,
        )
