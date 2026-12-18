//! Goal confirmation dialog: types, text, and the choose/step lifecycle.

use std::sync::Arc;

use super::{request, Panel};
use crate::app::App;
use crate::option_list::OptionList;
use crate::server::Client;

/// Where Esc or Cancel on a confirmation returns to.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Back {
    /// Top-level: close the panel.
    Close,
    /// Back to the goal detail panel.
    Detail,
    /// Back to the active goal's detail opened from the list.
    ListDetail,
    /// Back to the unified goal list.
    GoalList,
}

impl Back {
    /// The panel to return to, if any.
    pub fn panel(self) -> Option<Panel> {
        match self {
            Self::Close => None,
            Self::Detail => Some(Panel::Detail),
            Self::ListDetail => Some(Panel::ListDetail),
            Self::GoalList => Some(Panel::GoalList),
        }
    }
}

/// `goal_id` is the goal the confirmation opened on, so a goal that changed meanwhile is not touched.
pub struct Confirm {
    pub kind: ConfirmKind,
    pub goal_id: String,
    pub back: Back,
}

pub enum ConfirmKind {
    /// `/goal <objective>` while a goal is active: queue or replace.
    GoalActive(String),
    /// `/goal:replace <objective>`: replace the current goal.
    Replace(String),
    Clear,
    /// Disable the verify command on the current goal.
    DisableVerify,
    /// Clear the whole goal queue from the list.
    ClearQueue,
    /// Remove one queued goal from the list.
    RemoveQueued,
}

impl ConfirmKind {
    /// `(title, question, first_action)` the confirmation shows.
    pub fn text(&self) -> (&'static str, &'static str, &'static str) {
        match self {
            Self::GoalActive(_) => (
                "Goal active",
                "A goal is already active. Queue the new objective or replace the current goal?",
                "Queue at front",
            ),
            Self::Replace(_) => (
                "Replace goal",
                "Replace the current goal? Its progress is lost.",
                "Replace",
            ),
            Self::Clear => (
                "Clear goal",
                "Clear the goal? Its progress is lost.",
                "Clear",
            ),
            Self::DisableVerify => (
                "Disable verification",
                "Disable the verify command? Completion will no longer be machine-checked.",
                "Disable",
            ),
            Self::ClearQueue => (
                "Clear queue",
                "Remove every queued goal? The active goal keeps running.",
                "Clear queue",
            ),
            Self::RemoveQueued => ("Remove goal", "Remove this goal from the queue?", "Remove"),
        }
    }

    /// The option labels, the actions first and Cancel last.
    pub fn options(&self) -> &'static [&'static str] {
        match self {
            Self::GoalActive(_) => &["Queue at front", "Queue at back", "Replace", "Cancel"],
            Self::Replace(_) => &["Replace", "Cancel"],
            Self::Clear => &["Clear", "Cancel"],
            Self::DisableVerify => &["Disable", "Cancel"],
            Self::ClearQueue => &["Clear queue", "Cancel"],
            Self::RemoveQueued => &["Remove", "Cancel"],
        }
    }
}

/// Open a confirmation dialog for `kind` on `goal_id`.
pub fn confirm(app: &mut App, kind: ConfirmKind, goal_id: String, back: Back) {
    app.goal.list = OptionList::new(0);
    let confirm = Confirm {
        kind,
        goal_id,
        back,
    };
    app.goal.panel = Some(Panel::Confirm(confirm));
}

/// Move the confirmation's highlight, wrapping.
pub fn step(app: &mut App, down: bool) {
    let count = match &app.goal.panel {
        Some(Panel::Confirm(c)) => c.kind.options().len(),
        _ => 2,
    };
    app.goal.list.step(down, count, true, |_| true);
}

/// Enter or a click on the confirmation: run its action, or go back on Cancel.
pub fn choose(app: &mut App, client: &Arc<Client>) {
    // Match first: taking the panel unconditionally would eat a non-Confirm panel.
    if !matches!(app.goal.panel, Some(Panel::Confirm(_))) {
        return;
    }
    let Some(Panel::Confirm(confirm)) = app.goal.panel.take() else {
        return;
    };
    let selected = app.goal.list.selected();
    let goal_id = confirm.goal_id;
    let back = confirm.back;
    match &confirm.kind {
        ConfirmKind::GoalActive(objective) => match selected {
            0 => request::queue_append(app, client, objective.clone(), true),
            1 => request::queue_append(app, client, objective.clone(), false),
            2 => request::set(
                app,
                client,
                request::objective_params(Some(goal_id), objective),
            ),
            _ => app.goal.panel = back.panel(),
        },
        ConfirmKind::Replace(objective) => {
            if selected == 0 {
                request::set(
                    app,
                    client,
                    request::objective_params(Some(goal_id), objective),
                );
            } else {
                app.goal.panel = back.panel();
            }
        }
        ConfirmKind::Clear => {
            if selected == 0 {
                request::clear(app, client, goal_id);
            } else {
                app.goal.panel = back.panel();
            }
        }
        ConfirmKind::DisableVerify => {
            if selected == 0 {
                request::set_verify_disabled(app, client, goal_id, true);
            } else {
                app.goal.panel = back.panel();
            }
        }
        ConfirmKind::ClearQueue => {
            if selected == 0 {
                request::queue_clear(app, client);
            } else {
                app.goal.panel = back.panel();
            }
        }
        ConfirmKind::RemoveQueued => {
            if selected == 0 {
                request::queue_remove(app, client, goal_id);
            } else {
                app.goal.panel = back.panel();
            }
        }
    }
}
