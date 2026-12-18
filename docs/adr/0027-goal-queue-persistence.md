# 0027 Goal Queue and Persistence

## Decision

Each session maintains a durable FIFO queue of upcoming goals persisted to
`upcoming-goals.json` beside the session. The queue head auto-promotes when the
active goal completes, preserving objective, completion criterion, verify
command, fresh-context flag, and friendly name.

Cancellation (unlike completion) promotes the queue head as PAUSED — it never
auto-starts. Framework transitions (postpone, auto-unblock) keep the
start-the-next behavior.

The promoted goal inherits the predecessor's completion evidence as a handover
note, rendered as an untrusted block in the per-turn reminder. When the queued
goal carries its own handover note as well, the two are combined (labeled
"Completion evidence from the previous goal" and "Note queued with this goal")
so neither suppresses the other; a single source passes through unchanged.

Queued goals keep a stable identity: the id is minted at enqueue (`goal-<hex>`)
and preserved across re-queue, postpone, and promotion — promotion no longer
re-mints it, so telemetry and history see one goal across the queue boundary.

Users edit queued goals through the `goal/queue/update` RPC (objective, name,
token/cost budgets, handover): fields the client sent are applied, an explicit
null clears, an absent field keeps its value. The queue rides
`PublicSession.goalQueue` and every mutation pushes it whole as one
`/goalQueue` replace op on `session/updated` — model tool queueing, queue RPCs
and promotions alike — so every attached client applies the change directly,
with no fetch of its own. `goal/queue/list` stays the authoritative read for
attach, explicit refreshes, and servers that predate the push (ADR 0014).

Goal state persists as a snapshot in `goal.json`. Event-sourced persistence
(`goal-events.jsonl`) is a future direction; the snapshot remains the authoritative
store until that migration is planned and approved.

## Rationale

A durable queue lets the model decompose work into sequenced goals that survive
session restarts. Auto-promotion keeps autonomous work flowing without user
intervention between goals.

Snapshot persistence is simpler and already deployed. Event sourcing adds audit
capability but requires a migration path; it is deferred rather than blocked.

## Agent Guidance

- Write queue mutations atomically; version the file format.
- Preserve all goal fields and the goal id through queue operations (append,
  promote, postpone, re-queue).
- Push the queue whole on every mutation — one `/goalQueue` replace op on
  `session/updated`, grafted into translated updates like the goal and loops —
  so clients apply it directly; they re-pull `goal/queue/list` only on attach,
  on explicit refresh, or against servers that predate the push (ADR 0014).
- Do not migrate to event sourcing without a separate approved ADR update.

## Flag To User When

- A queue operation drops goal fields (criterion, verify command, handover).
- Cancellation auto-starts the next goal instead of promoting paused.
