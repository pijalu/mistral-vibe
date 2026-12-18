# 0030 Goal Autonomy Gating

## Decision

Model goal tool calls are gated per call, not per tool name. Goal tools run in
the runtime's `classify` mode: the direct path decides each call through the
Host-bound `ToolPolicy`, the Session API path through the resolver branch in
`_unified_permissions._decide_provided`. Both apply the deterministic rules in
`vibe/app_server/_goal_policy.py`:

- Dangerous mutations (cancel, replace, verify/criterion/timeout edits) always
  ask the user; with no responder they fail closed.
- Starting goal work (create, resume, promote, postpone, queue) follows
  `goals.autonomy`: `off` denies, `auto` allows, `ask` (the default) asks the
  user. Smart/auto-approve answer through the existing gate.
- Everything else (get, list, complete, pause, block, budgets, todos, reorder)
  is ungated.

A configured tool permission still wins when it is the more restrictive of the
two. The controller keeps its fail-closed errors as a backstop for calls that
bypass the policy.

The direct path binds the goal-aware `ToolPolicy` except when Smart Approve
classifies in the runtime (`smart_approve_in_app_server = false`, the default):
a bound policy replaces the runtime's own classifier for every classify-mode
call, so binding there would hijack smart approve for all tools. In that
configuration direct-path goal calls run through the runtime's classifier
instead of the deterministic rules (still gated, where they ran ungated
before); the Session API path applies the deterministic rules in every
configuration, and the controller backstops still fail closed on user-only
operations.

`goals.hints` (`off` | `default` | `strong`, default `default`) controls how
strongly the model is prompted to use goal tooling: `strong` adds a goal-work
paragraph to the surface instructions, `off` strips the usage urging from the
goal tool descriptions, `default` keeps today's text.

After completing a goal with a queued successor, the model ends its turn
without further tool calls so the driver triggers the successor. Continuations
never start mid-turn.

## Rationale

The runtime's approval modes are per tool name, so per-action gating inside the
unified tool (ADR 0025) is impossible through the mode map alone. `classify`
mode exists for exactly this: a Host-bound policy decides each call from its
arguments, while the runtime keeps prompting, session grants, and outcome
records. Deterministic rules beat an LLM classifier here: the gate must be
predictable, config-driven, and free of per-call classifier cost.

Autonomy as config lets each user choose between full autonomy and
approval-gated goal work without code changes; smart/auto-approve compose with
it through the existing gate.

## Agent Guidance

- Add new goal operations to `classify_goal_call` in `_goal_policy.py`; both
  gating paths read it, so no per-surface rules.
- Never gate read-only or status-update operations; the user scoped the gate
  to start ops and dangerous mutations.
- Keep the controller backstops: policy bypasses (tests, direct `run_tool`)
  must still fail closed on dangerous mutations.
- Do not start a continuation while a turn is running; yield the turn instead.

## Flag To User When

- A dangerous mutation runs without the user being asked.
- A start operation runs while `goals.autonomy = "off"`.
- A continuation starts mid-turn.
