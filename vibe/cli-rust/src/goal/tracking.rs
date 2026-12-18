//! Goal state tracking from session updates: patches, turn flags, notifications.

use serde::Deserialize;
use serde_json::{json, Value};

use super::format;
use crate::app::{App, Severity};
use crate::server::{GoalStatus, PublicGoal, UpcomingGoal};
use crate::terminal_notifier::NotificationContext;

/// Adopt the goal of a session state; `attached` offers the resume choice for a suspended goal.
pub fn adopt(app: &mut App, goal: Option<Box<PublicGoal>>, attached: bool) {
    let goal = goal.map(|goal| *goal);
    let suspended = goal.as_ref().is_some_and(PublicGoal::suspended);
    app.goal.resume_prompt = suspended && (attached || app.goal.resume_prompt);
    match &goal {
        None => {
            app.goal.panel = None;
            app.goal.queue.clear();
        }
        // The active goal is not queued behind itself: a promoted goal leaves the cache.
        Some(active) => app.goal.queue.retain(|queued| queued.id != active.goal_id),
    }
    app.goal.goal = goal;
}

/// Follow the `/goalQueue` ops of a `session/updated` patch for the current
/// session: the pushed queue replaces the cache whole, so a server-side
/// mutation reaches the client with no fetch of its own (ADR 0027).
/// Returns true when an op applied.
pub fn track_queue_patch(app: &mut App, params: &Value) -> bool {
    let other = params["sessionId"].as_str();
    if other.is_some_and(|id| {
        app.session
            .session_id
            .as_deref()
            .is_some_and(|own| own != id)
    }) {
        return false;
    }
    let goals: Option<Vec<UpcomingGoal>> = crate::utils::json::replace_ops(&params["patch"])
        .filter(|(path, _)| *path == "/goalQueue")
        .last()
        .and_then(|(_, value)| {
            crate::utils::json::lenient_opt(value.clone())
                .ok()
                .flatten()
        });
    let Some(goals) = goals else {
        return false;
    };
    super::event::apply_event(app, super::event::Event::QueueList(goals));
    true
}

/// Apply the `/goal` ops of a `session/updated` patch for the current session.
/// Returns true when the active goal's id changed: a promotion moved the queue.
pub fn track_patch(app: &mut App, params: &Value) -> bool {
    let other = params["sessionId"].as_str();
    if other.is_some_and(|id| {
        app.session
            .session_id
            .as_deref()
            .is_some_and(|own| own != id)
    }) {
        return false;
    }
    let ops: Vec<Value> = params["patch"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|op| {
            op["path"]
                .as_str()
                .is_some_and(|path| path == "/goal" || path.starts_with("/goal/"))
        })
        .cloned()
        .collect();
    if ops.is_empty() {
        return false;
    }
    let mut doc = match &app.goal.goal {
        Some(goal) => json!({ "goal": goal }),
        None => json!({}),
    };
    crate::transcript::apply_json_patch(&mut doc, &ops);
    let decoded = doc.get("goal").map(PublicGoal::deserialize);
    let goal = match decoded {
        None => None,
        Some(Ok(goal)) => Some(Box::new(goal)),
        Some(Err(_)) => {
            // An undecodable patch must not clear the goal and panels silently.
            crate::ui::notice::show_sticky(
                app,
                Severity::Warning,
                "The goal update was unreadable; showing the previous goal.",
            );
            return false;
        }
    };
    let previous = app.goal.goal.as_ref().map(|goal| goal.status);
    let previous_id = app.goal.goal.as_ref().map(|goal| goal.goal_id.clone());
    adopt(app, goal, false);
    let id_changed =
        previous_id.as_deref() != app.goal.goal.as_ref().map(|goal| goal.goal_id.as_str());
    notify_transition(app, previous);
    id_changed
}

/// A goal that stopped on its own tells the user, like a finished turn.
fn notify_transition(app: &mut App, previous: Option<GoalStatus>) {
    let Some(goal) = app.goal.goal.as_ref() else {
        return;
    };
    let status = goal.status;
    if previous == Some(status) {
        return;
    }
    let message = match status {
        GoalStatus::Complete => "Goal complete",
        GoalStatus::Blocked => "Goal blocked",
        GoalStatus::BudgetLimited => format::stop_message(goal.reached_budget),
        GoalStatus::UsageLimited => "Goal stopped: usage limit",
        _ => return,
    };
    app.goal.notified = true;
    let context = NotificationContext::Goal {
        message,
        complete: status == GoalStatus::Complete,
    };
    app.terminal_notifier.notify(context, crate::clock::now());
}

/// Turn `turn_id` starts; `user_turn` when it runs a prompt the user sent (it
/// has a queue item), as opposed to a goal continuation the server started.
pub fn turn_started(app: &mut App, turn_id: Option<String>, user_turn: bool) {
    let session = app.session.session_id.clone();
    running(app, session, turn_id);
    app.goal.user_turn = user_turn;
}

/// Re-read the running turn and whether it is the user's from the turns of
/// `session_id`'s state, so a snapshot, reconnect or session switch does not
/// keep flags that belong to another turn or session.
pub fn sync_running_turn(app: &mut App, session_id: &str, turns: Option<&[Value]>) {
    let turn = turns
        .unwrap_or_default()
        .iter()
        .find(|turn| turn["status"].as_str() == Some("in_progress"));
    let turn_id = turn.and_then(|turn| turn["id"].as_str()).map(str::to_owned);
    running(app, Some(session_id.to_owned()), turn_id);
    app.goal.user_turn = turn.is_some_and(|turn| turn["queueItemId"].as_str().is_some());
}

/// A notification fired for another turn or session must not silence this one.
fn running(app: &mut App, session: Option<String>, turn_id: Option<String>) {
    let running = (session, turn_id);
    if app.goal.running != running {
        app.goal.notified = false;
        app.goal.running = running;
    }
}

/// Whether a finished turn stays silent: a continuation of a goal that keeps
/// working, or a turn whose goal already notified. The user's own prompts
/// always tell them their answer landed.
pub fn quiet_turn_end(app: &App) -> bool {
    app.goal.notified || (!app.goal.user_turn && status(app) == Some(GoalStatus::Active))
}

pub fn status(app: &App) -> Option<GoalStatus> {
    app.goal.goal.as_ref().map(|goal| goal.status)
}

/// Whether the active goal runs no turn yet: promoted or just set, before its first turn.
/// `running` is notification-dedup state that a turn end never clears, so the
/// session's active turn is the liveness signal here.
pub fn starting(app: &App) -> bool {
    app.goal.goal.as_ref().is_some_and(|goal| {
        goal.status == GoalStatus::Active
            && goal.time_used_seconds == 0
            && app.session.active_turn_id.is_none()
    })
}

/// The number of queued goals waiting behind the active one.
pub fn queue_count(app: &App) -> usize {
    app.goal.queue.len()
}
