# Autonomous Goals — Blueprint

Reference design for turning Vibe's single-goal support into a first-class
autonomous-work system: a durable goal queue, clean-context handover between
goals, verified completion, and user oversight of everything the model does.

This document explains the approach. The design decisions live in ADRs
[0025](#adrs) through 0030; the reference implementation is the
`feature/autonomous-goal` branch (single commit, rebased on v3.2.7).

The approach is ported from [goa](https://github.com/pijalu/goa), a Go
terminal-native coding agent whose goal tooling treats goals as first-class
citizens of autonomous work.

## 1. Problem

Vibe can set one goal per session. Autonomous multi-step work needs more:

- **Chaining.** Finishing one goal should start the next without user
  re-prompting, across turns and restarts.
- **Continuity.** A successor goal must receive the predecessor's completion
  evidence, and may run on a clean context so long sessions don't degrade.
- **Verified completion.** "Done" must be proven (a verify command, recorded
  evidence), not asserted.
- **Oversight.** The user must see the whole queue (position X of Y), edit,
  reorder, pause, or clear it — and dangerous model mutations must pass an
  approval gate.

## 2. Principles

1. **Goals are first-class.** A goal is durable session state with its own
   lifecycle (active, paused, blocked, complete), budgets, todos, and
   verification — not a prompt convention.
2. **Server-owned, thin client.** State, persistence, tool dispatch, and
   gating live in the app server (ADR 0002); the Rust TUI and other clients
   only render and send intents (ADR 0016).
3. **Autonomy is gated.** The model may drive goal work, but dangerous
   mutations (cancel, replace) are user-only and every model goal operation
   can require per-call approval (ADR 0030).
4. **Evidence over assertion.** Completion is gated by a done-gate; the
   default mode requires a reason, and verify commands can execute on
   completion (ADR 0026).
5. **Untrusted data is tagged.** User-provided objective/handover text reaches
   the model inside `<untrusted_*` tags, HTML-escaped (ADR 0029).
6. **Additive wire contract.** Every field and RPC is additive with null
   defaults, so older servers/clients keep working under version skew
   (ADR 0014).

## 3. Architecture

```
model ──goal tools──▶ UnifiedGoalHost (app server) ──▶ GoalStore (persistence)
                       │  action dispatcher             ├─ active goal state
                       │  done-gate + verify            ├─ durable FIFO queue
                       │  autonomy gating               └─ accounting (turns)
                       ▼
                 session/updated notifications
                   ├─ /goal patch (active goal)
                   └─ /goalQueue replace op (whole queue, every mutation)
                       ▼
                 TUI / Desktop / ACP clients (render + user intents)
```

- **Tool surface (model-facing).** Four tools: `get_goal`, `create_goal`,
  `update_goal` (status transitions: active/complete/blocked/paused, with
  reason and unblock expectation), and the unified `goal` tool whose action
  dispatcher exposes `get`, `list`, `create`, `update`, `set_budget`,
  `add_todo`, `update_todo`, `cancel`, `reorder`, `postpone`, `promote`.
  `list` returns the active goal plus every queued goal with its id,
  objective, handover, and budgets; `reorder`/`promote` validate `goal_id`
  before any mutation and fail loudly on unknown ids.
- **User RPCs.** `goal/set`, `goal/clear`, `goal/verify`, and
  `goal/queue/{list,append,remove,reorder,update,clear}` — the same operations
  the TUI's list pane drives.
- **State pushes.** Every queue mutation pushes the whole queue as one
  `{op: "replace", path: "/goalQueue"}` operation on `session/updated`, so
  attached clients apply it with no fetch; clients that predate the push
  re-pull `goal/queue/list` on attach and on goal-affecting notices.
- **Persistence.** Goal state and the upcoming-goals queue are session files,
  restored on resume/restart; terminal goal records are retained
  `goals.retention_days` (default 30).

## 4. Queue mechanics

- Durable FIFO of upcoming goals; each entry preserves every settable field
  (objective, budgets, handover, fresh-context flag, verify command).
- Completing (or cancelling) the active goal promotes the queue head; the
  promoted goal receives the completion evidence as its handover, combined
  with the note queued with it.
- `pause_after_complete` (`/goal pause:next`) promotes the successor PAUSED so
  the user can review the completion evidence before it starts.
- The driver auto-starts a promoted goal as a continuation turn with no user
  action; a fresh-context goal starts from objective + handover only.
- Reorder/promote by the model are validated before any mutation; unknown ids
  fail loudly instead of silently no-oping.

## 5. Handover chain and fresh context

- At create time and on promotion, `fresh_context` (per goal, and a
  `goals.fresh_context` default) runs the goal on a clean context: objective +
  handover only, prior conversation kept in the transcript but not sent.
- The handover block is the predecessor's completion evidence plus the queued
  note, delivered to the successor inside `<untrusted_handover>` tags.
- This is the continuity mechanism: long autonomous chains don't accumulate
  context, and each goal inherits exactly what it needs.

## 6. Done-gate and verification

- `goals.done_gate`: `evidence` (default — completion requires a reason),
  `verify` (adds a challenge round-trip), `off`.
- `goals.verify_commands` executes a goal's recorded verify command at
  completion (hard timeout `goals.verify_timeout_seconds`, default 120s);
  failures escalate messaging after `goals.max_verify_failures` and never
  auto-block.
- Optional independent judge (`goals.judge`: off/same/model id) audits
  completion; judge errors fail open.
- Stall watchdog (`goals.stall_turns`) challenges stalled turns; a blocked goal
  with justification can spawn an investigation goal (`goals.auto_unblock`)
  and re-queue itself at the front with a handoff note.

## 7. Autonomy gating and approval

- `goals.autonomy`: `off` (model cannot start goal work), `ask` (default —
  starting goal work prompts the user), `auto` (full autonomy). Dangerous
  mutations (cancel, replace, verify edits) prompt in every mode; cancel and
  replace are user-only operations.
- Smart/auto-approve can answer the prompts automatically; the deterministic
  per-call policy classifies every model goal operation.
- `goals.hints`: `off` / `default` / `strong` controls how strongly the model
  is urged to use goal tooling (tool description urging + per-turn reminders).

## 8. Budgets

Turn, token, wall-clock, and cost budgets per goal; `set_budget` probes the
unified tool live; `goals.default_turn_budget` (default 50, -1 unlimited) is
the implicit ceiling for new goals. Accounting carries across promotion, so a
successor inherits the session's usage baseline.

## 9. User surface (TUI)

- `/goal <objective>` sets a goal; while one is active it asks: queue at
  front/back, replace, or cancel.
- `/goal list` (aliases `/goal:list`, `/goal:manage`) opens the goal list
  pane: every goal as a selectable `(position/total)` row — active as `▶ 1/N`,
  queued after it — navigable with `j`/`k` or mouse; `Enter` views, `e` edits
  (objective, budgets, handover, fresh-context toggle), `u`/`n` reorder, `d`
  removes, `c` clears the queue, `p`/`r` pause/resume, `Esc` back/close.
- The rail goal chip opens the same pane (click or `g`); a second click
  toggles it shut. The chip shows `‖ goal paused · 1/2` style status.
- `/goal:next`, `/goal:next:front`, `/goal:next:last`, `/goal:replace`,
  `/goal:pause:next`, `/goal:verify`, `/goal edit`, `/goal pause|resume|clear`.
- Typing `goal list` (no slash) also opens the pane.

## 10. Goal-linked todos

During a goal, `todo_list` calls route to the goal's own todo list; goal
todos know no "cancelled" — done is the only terminal state, and completing
the goal can be blocked by open todos (ADR 0028).

## 11. Telemetry

`vibe.goal_challenged`, `vibe.goal_verify_passed`, `vibe.goal_verify_failed`,
`vibe.goal_judge_error`, `vibe.goal_stall_detected`, `vibe.goal_auto_blocked`,
`vibe.goal_auto_unblock_spawned`, `vibe.goal_queue_promoted` (ADR 0008
instrumentation rules apply).

## 12. Configuration reference

| Field | Default | Meaning |
| --- | --- | --- |
| `goals.done_gate` | `evidence` | `verify` / `evidence` / `off` completion gating |
| `goals.autonomy` | `ask` | `off` / `ask` / `auto` model goal autonomy |
| `goals.hints` | `default` | `off` / `default` / `strong` usage urging |
| `goals.verify_commands` | `true` | execute verify commands at completion |
| `goals.verify_timeout_seconds` | `120` | hard bound per verify run (1–3600) |
| `goals.max_verify_failures` | `3` | failures before messaging escalates (-1 uncapped) |
| `goals.stall_turns` | `0` | stale turns before a stall challenge (0 disables) |
| `goals.default_turn_budget` | `50` | implicit turn ceiling for new goals (-1 unlimited) |
| `goals.judge` | `off` | independent completion auditor (off/same/model id) |
| `goals.fresh_context` | `false` | default clean-context run for new goals |
| `goals.auto_unblock` | `true` | spawn an investigation goal on justified blocks |
| `goals.retention_days` | `30` | days to keep terminal goal records (0 forever) |

## 13. ADRs

| ADR | Scope |
| --- | --- |
| [0025 Unified Goal Tool](adr/0025-unified-goal-tool.md) | Tool surface, action dispatcher, args/results, dangerous-mutation confirmation |
| [0026 Goal Done-Gate and Verification](adr/0026-goal-done-gate.md) | Completion gating, verify commands, criteria, failure handling |
| [0027 Goal Queue and Persistence](adr/0027-goal-queue-persistence.md) | Queue, upcoming-goals persistence, promotion/demotion, state pushes |
| [0028 Goal-Linked Todos](adr/0028-goal-linked-todos.md) | todo_list routing during goals, completion blocking |
| [0029 Goal Prompt and Self-Goal Enforcement](adr/0029-goal-prompt-strategy.md) | Tool description, per-turn reminders, untrusted data tagging |
| [0030 Goal Autonomy Gating](adr/0030-goal-autonomy-gating.md) | Autonomy modes, per-call approval, `goals.autonomy` / `goals.hints` |

## 14. Testing strategy

- App-server unit suites per module (goal state, queue, policy, verify,
  watchdog, judge, telemetry) plus the unified-permission and
  provided-tools suites.
- `backend_contract` runs the goal flows against both runtimes and both
  Session API paths.
- Rust unit tests for the list pane, queue cache refresh, and tracking.
- `client-e2e` scenarios with committed SVG goldens cover the pane, the rail
  chip toggle, the queue push, and the promotion chain.
- The feature was dogfooded live: multi-goal chains with fresh contexts and
  handovers, pause/resume, block/auto-unblock, reorder/promote, and the
  cancel approval gate, all exercised through the model-facing tools.

## 15. Deliberately out of scope

- **Sub-agent goals.** Sub-agents do not get their own goal queues; the goal
  system is per top-level session.
- **Model-side cancel/replace.** These stay user-only in every autonomy mode;
  the model can request them but the gate refuses without an interactive user.
