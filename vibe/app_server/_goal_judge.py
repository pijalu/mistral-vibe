"""Independent completion judge (ADR 0026, P3).

An optional second, semantic auditor that reviews a confirmed completion
before the goal closes. The judge is read-only: it sees only the objective,
the recorded criterion, and the claimed evidence. It must end with
``VERDICT: PASS`` or ``VERDICT: FAIL``.

Fail-open: judge errors (model resolution, stream failure, unparseable
verdict) never block completion — they emit telemetry only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

__all__ = [
    "JUDGE_PROMPT",
    "GoalJudge",
    "JudgeInput",
    "JudgeVerdict",
    "parse_judge_verdict",
]

MAX_JUDGE_EVIDENCE_CHARS = 8_000

JUDGE_PROMPT = """\
You are an independent completion auditor for an AI coding agent's goal.

You are given:
1. The goal's objective
2. The recorded completion criterion
3. The evidence the agent claims proves completion

Your job: decide whether the evidence genuinely proves the criterion is met.

Rules:
- Be skeptical. Prose assertions without concrete proof (command outputs, test
  results, file contents) are NOT sufficient evidence.
- The evidence must directly address the completion criterion.
- Do NOT run any tools. Do NOT modify anything. You are read-only.

Respond with EXACTLY one of:
VERDICT: PASS
VERDICT: FAIL

On the next line, give a one-sentence rationale.\
"""


@dataclass(frozen=True, slots=True)
class JudgeInput:
    """The case presented to the completion judge."""

    objective: str
    completion_criterion: str
    evidence: str


@dataclass(frozen=True, slots=True)
class JudgeVerdict:
    """The judge's decision."""

    passed: bool
    rationale: str


class GoalJudge(Protocol):
    """Independent auditor for confirmed completions.

    Implementations must be read-only. Errors are treated as fail-open by the
    caller — a broken judge never wedges goals.
    """

    async def judge(self, input: JudgeInput) -> JudgeVerdict: ...


def parse_judge_verdict(response: str) -> JudgeVerdict:
    """Parse the judge's response into a verdict.

    Looks for ``VERDICT: PASS`` or ``VERDICT: FAIL`` (case-insensitive).
    The rationale is the text after the verdict line.
    Raises ValueError for unparseable responses (caller treats as fail-open).
    """
    text = response.strip()
    upper = text.upper()

    if "VERDICT: PASS" in upper:
        passed = True
        marker = "VERDICT: PASS"
    elif "VERDICT: FAIL" in upper:
        passed = False
        marker = "VERDICT: FAIL"
    else:
        raise ValueError("Judge response contains no VERDICT line.")

    # Rationale is everything after the verdict marker.
    idx = upper.find(marker)
    rationale = text[idx + len(marker) :].strip()
    return JudgeVerdict(passed=passed, rationale=rationale)


def build_judge_input(
    objective: str, completion_criterion: str, evidence: str
) -> JudgeInput:
    """Build the judge input, capping evidence length."""
    return JudgeInput(
        objective=objective[:4000],
        completion_criterion=completion_criterion[:2000],
        evidence=evidence[:MAX_JUDGE_EVIDENCE_CHARS],
    )
