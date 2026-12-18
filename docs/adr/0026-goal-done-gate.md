# 0026 Goal Done-Gate and Verification

## Decision

Model-initiated goal completion passes through a configurable done-gate before
the goal closes. Three modes exist: `verify` (challenge round-trip), `evidence`
(reason required, single call), and `off` (immediate close). The default is
`evidence` (`goals.done_gate`).

In `verify` mode, the first `complete` call is intercepted: the goal stays
active and the tool returns a challenge restating the completion criterion. The
model self-audits, then calls `complete` again with `reason` citing concrete
evidence. Only then does machine verification run.

A goal may record a `verifyCommand` — a shell command executed at completion.
Exit 0 passes; non-zero rejects with the output tail. Execution is bounded by a
configurable timeout. Consecutive failures escalate messaging at
`max_verify_failures` but never auto-block the goal.

Open goal todos block gated completion. The gate applies only to model-initiated
completions of goals with a recorded criterion; user and runtime completions
bypass it.

## Rationale

Unverified completions let the model assert success without proof. The
done-gate forces evidence-based completion and optional machine verification,
making goal closure trustworthy.

The challenge round-trip catches premature completion claims. Machine
verification catches cases where the model's self-audit is wrong.

## Agent Guidance

- Implement the gate as pure functions in the state module; keep I/O (command
  execution) in a separate verifier port.
- Run verification without holding the goal lock; close only if state is
  unchanged.
- Track verification failure streaks in-memory; reset on status change.
- Never auto-block on verification failure — the model fixes the work.

## Flag To User When

- A completion bypasses the done-gate for a model-initiated request.
- Verification failure auto-blocks or parks the goal instead of letting the
  model fix it.
