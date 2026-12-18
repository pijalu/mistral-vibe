# 0029 Goal Prompt and Self-Goal Enforcement

## Decision

The goal tool description instructs the model to put non-trivial work in a goal
even when nobody asked. The rationale: the done-gate is the point — a recorded
completion criterion and verify command prove the result instead of the model
asserting it.

Per-turn goal reminders split into a static cacheable portion (objective,
criterion, verify command, handover, behavioral rules) and a dynamic portion
(status, counters, budgets, todo summary) appended as a user message each turn.

All user-provided goal data (objective, criterion, handover, expectation) is
wrapped in `<untrusted_*` tags with HTML escaping. The model is told to treat
these as data, not instructions.

Blocked and paused goals carry proactive-resume instructions: any user phrasing
asking to continue triggers an immediate resume in the same turn. The model may
also resume a paused goal — or a blocked goal that is still current — via
`update` with `status: "active"`; a blocked goal re-queued by auto-unblock is no
longer current and fails with a clear conflict instead of a misleading error.

`goals.hints` (`off` | `default` | `strong`) controls how strongly the model is
prompted to use goal tooling: `strong` adds a goal-work paragraph to the surface
instructions, `off` strips the usage urging from the tool descriptions,
`default` keeps today's text (ADR 0030).

After completing a goal with a queued successor, the model ends its turn
without further tool calls so the driver triggers the successor; continuations
never start mid-turn.

## Rationale

Prior guidance ("only when the user explicitly asks") prevented the model from
using goals for multi-step work, losing the verification benefit. Proactive
goal creation with done-gate enforcement produces verifiable outcomes.

Split static/dynamic reminders preserve prompt caching: the static portion is
byte-identical across turns, so the provider cache stays warm. The dynamic
portion rides as a user message, not in the system prompt.

Untrusted tagging prevents prompt injection through goal objectives or handover
notes carried from predecessor goals.

## Agent Guidance

- Keep the static reminder byte-identical for the same goal across turns.
- Append dynamic progress as a user message, not in the system prompt.
- HTML-escape all user-provided text inside `<untrusted_*` tags.
- Include proactive-resume instructions in blocked and paused notes.
- Wire usage hints through `goals.hints`; keep the active-goal reminder itself
  independent of it (it is goal mode, not a usage hint).
- Yield the turn after completing a goal with a queued successor.

## Flag To User When

- The tool description discourages proactive goal creation.
- User-provided goal data reaches the model without untrusted tagging.
- The static reminder changes between turns for an unchanged goal.
