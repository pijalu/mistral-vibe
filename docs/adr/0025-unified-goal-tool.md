# 0025 Unified Goal Tool

## Decision

Goal management exposes one `goal` tool with an `action` dispatcher instead of
separate per-operation tools. The tool consolidates create, update, get,
set_budget, add_todo, update_todo, list, cancel, reorder, postpone, and promote
behind a single schema.

When `action` is omitted, it is inferred from payload fields (e.g. `status` →
`update`, `objective` → `create`). This keeps the tool array small for prompt
caching while allowing the model to omit the action field on obvious calls.

Dangerous mutations (cancel, replace, disable verify, re-scope verify, drop
criterion/todo) require explicit user confirmation, gated per call as ADR 0030
describes: goal tools run in the runtime's `classify` mode and a bound
`ToolPolicy` (direct path) or the Session API resolver branch decides each
call from its arguments. With no interactive user available, they fail
closed — the model reports the situation rather than retrying. The controller
keeps its own fail-closed errors as a backstop for calls that bypass the
policy.

`update`, `get`, `reorder` and `promote` validate `goal_id` when given: an
unknown or mismatched id fails with a clear error instead of silently
targeting the wrong goal or no-oping. Update and get target the active goal
only; reorder and promote target a queued goal.

`list` returns the active goal plus every queued goal with its id, objective,
handover and budgets, so the model can see the queue and target it with
reorder and promote. A queue count alone is not a view of the queue.

## Rationale

One fixed schema keeps the tool array stable for prompt caching. A single
dispatcher centralizes validation, permission checks, and audit logging. Action
inference tolerates common model slips without erroring.

Separate tools fragment the contract and multiply schema tokens. Per-action
tools also make it harder to enforce cross-cutting policies like confirmation
gates.

## Agent Guidance

- Add new goal operations as actions on the unified tool, not as new tools.
- Keep the action enum and payload fields in one pydantic model.
- Route dangerous mutations through the per-call gate (ADR 0030) before
  applying; keep the controller backstop for calls that bypass it.
- Validate `goal_id` on update/get/reorder/promote; never silently ignore it
  or no-op on an unknown id — check it before any mutation, promote included.
- Test action inference for every payload-field combination.

## Flag To User When

- A new goal operation cannot fit the action-dispatch model.
- A dangerous mutation is applied without user confirmation.
