//! Goal request results: the event enum, their application, and notices.

use super::{ListState, Panel};
use crate::app::{App, Severity};
use crate::server::{RpcError, UpcomingGoal};

pub const CONFLICT_MESSAGE: &str = "The goal changed elsewhere; showing the latest.";
pub const UNSUPPORTED_MESSAGE: &str = "This app server does not support goals.";
pub const BAD_RESPONSE: &str = "Unexpected server response; try again.";

/// A goal request's answer; success needs no work, the patch already moved the goal.
pub enum Event {
    Done,
    /// The notice, and the panel to reopen so a rejected edit keeps its text.
    Failed(Severity, String, Option<Panel>),
    /// A queue response: the server's queued goals replace the cache.
    QueueList(Vec<UpcomingGoal>),
    /// The queue after a reorder; `down` moves the list's highlight with the item.
    QueueReordered(Vec<UpcomingGoal>, bool),
    /// The queue after a queued goal's edit.
    QueueUpdated(Vec<UpcomingGoal>),
    /// The queue was cleared; the response's `cleared` goals were removed, not kept.
    QueueCleared,
    /// The verify response, shown as a notice.
    VerifyResult(bool, String),
}

/// Clamp the list's highlight to the current row count.
fn clamp_list(app: &mut App) {
    let max = super::list::row_count(app).saturating_sub(1);
    let selected = app.goal.list_state.rows.selected().min(max);
    app.goal.list_state.rows.select(selected);
}

/// Apply a goal request's answer: update the cached queue, show notices, and
/// reopen a rejected edit of a goal that is still there on its latest revision.
pub fn apply_event(app: &mut App, event: Event) {
    match event {
        Event::QueueList(goals) | Event::QueueUpdated(goals) => {
            app.goal.queue = goals;
            clamp_list(app);
        }
        Event::QueueReordered(goals, down) => {
            app.goal.queue = goals;
            let max = super::list::row_count(app).saturating_sub(1);
            let selected = app.goal.list_state.rows.selected();
            let next = match down {
                true => (selected + 1).min(max),
                false => selected.saturating_sub(1),
            };
            app.goal.list_state.rows.select(next);
        }
        Event::QueueCleared => {
            app.goal.queue = Vec::new();
            app.goal.list_state = ListState::default();
        }
        Event::VerifyResult(verified, message) => {
            let severity = if verified {
                Severity::Information
            } else {
                Severity::Warning
            };
            crate::ui::notice::show_sticky(app, severity, &message);
        }
        Event::Failed(severity, text, panel) => {
            crate::ui::notice::show_sticky(app, severity, &text);
            let Some(panel) = panel else {
                return;
            };
            if app.goal.panel.is_some() {
                return;
            }
            match panel {
                Panel::Edit { mut form, back } => {
                    let Some(goal) = &app.goal.goal else {
                        return;
                    };
                    if form.goal_id == goal.goal_id {
                        form.revision = goal.revision;
                        app.goal.panel = Some(Panel::Edit { form, back });
                    }
                }
                Panel::QueueEdit { form } => {
                    app.goal.panel = Some(Panel::QueueEdit { form });
                }
                _ => {}
            }
        }
        Event::Done => {}
    }
}

/// The notice a failed goal request shows.
pub fn failure_notice(error: &RpcError) -> (Severity, String) {
    if error.is_method_not_found() {
        return (Severity::Warning, UNSUPPORTED_MESSAGE.to_owned());
    }
    if error.code() == "conflict" {
        return (Severity::Warning, CONFLICT_MESSAGE.to_owned());
    }
    let text = match error.message.is_empty() {
        true => format!("Goal request failed ({})", error.code()),
        false => error.message.clone(),
    };
    (Severity::Error, text)
}
