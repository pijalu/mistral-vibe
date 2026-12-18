# 0028 Goal-Linked Todos

## Decision

When a goal is active, the `todo_list` tool operates on the goal's linked todo
list instead of the session list. Goal todos are blank at goal start, contained
by the goal (they die with it), and surfaced to the model each turn in the
dynamic progress reminder.

The session todo list is preserved underneath and resurfaces when the goal ends.
`remove` and `clear` are refused while goal-linked — items are marked `done`
instead.

A gated `complete` is rejected while any goal todo is not `done`. The stall
watchdog fingerprints todo status transitions as progress signal.

Goal todos use a lightweight model: `id`, `title`, `status` (pending /
in_progress / done). They are deliberately simpler than goals — no budgets, no
lifecycle, no scheduling.

## Rationale

Goal-linked todos give the model a self-tracking mechanism for multi-step work
within an autonomous goal. Surfacing them each turn keeps remaining work visible
without relying on the model to remember.

Completion blocking prevents the model from closing a goal with unfinished
checklist items. Stall fingerprinting uses todo transitions as an objective
progress signal.

## Agent Guidance

- Route `todo_list` operations to the goal list when a goal is active.
- Refuse `remove`/`clear` on goal-linked todos; suggest marking done.
- Include the todo summary in the dynamic per-turn reminder.
- Check for open todos before allowing gated completion.

## Flag To User When

- Session todos leak into a goal-linked list (or vice versa).
- A gated completion succeeds with open goal todos.
