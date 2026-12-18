//! `/goal`: the session goal the server works toward, rendered as a row and panels.

use std::sync::Arc;

use crate::app::{App, Severity};
use crate::focus::Focus;
use crate::option_list::{OptionList, SingleAction};
use crate::server::{Client, GoalSetParams, GoalStatus, PublicGoal, UpcomingGoal};

pub mod confirm;
pub mod edit;
pub mod event;
pub mod format;
mod keys;
pub mod list;
mod notice;
pub mod queue;
pub mod queue_edit;
pub mod refresh;
pub mod request;
pub mod tracking;

pub use confirm::{choose, step, Back, Confirm, ConfirmKind};
pub use edit::EditForm;
pub use event::Event;
pub use keys::{handle_key, handle_prompt_key, is_prompt_key, paste};
pub use list::ListState;
pub use queue::{queue_next_front, queue_next_last};
pub use queue_edit::QueueEditForm;
pub use request::apply_event;
pub use tracking::{
    adopt, queue_count, quiet_turn_end, starting, status, sync_running_turn, track_patch,
    track_queue_patch, turn_started,
};

pub const NO_GOAL: &str = "No goal set. Use /goal <objective>.";

/// Goal state: the server's goal, the open panel and the resume choice.
#[derive(Default)]
pub struct State {
    pub goal: Option<PublicGoal>,
    /// Queued goals waiting to become active, from the last queue response or refresh.
    pub queue: Vec<UpcomingGoal>,
    pub panel: Option<Panel>,
    /// The confirmation's option list.
    pub list: OptionList<SingleAction>,
    /// The unified goal list's selection state.
    pub list_state: ListState,
    /// Offered once when an attach finds a goal the closed session suspended.
    pub resume_prompt: bool,
    /// A goal notification fired since the current turn started.
    notified: bool,
    /// The session and running turn `notified` belongs to.
    running: (Option<String>, Option<String>),
    /// The current turn runs a prompt the user sent, not a hidden continuation.
    user_turn: bool,
}

/// The goal bottom app; a panel opened from the list goes back to it on Esc.
pub enum Panel {
    /// The active goal's detail, opened top-level: Esc closes.
    Detail,
    /// The active goal's detail, opened from the list: Esc returns to the list.
    ListDetail,
    Edit {
        form: Box<EditForm>,
        back: Back,
    },
    /// A queued goal's edit form; Esc returns to the list.
    QueueEdit {
        form: Box<QueueEditForm>,
    },
    /// A queued goal's reduced detail; Esc returns to the list.
    QueuedDetail {
        goal_id: String,
    },
    Confirm(Confirm),
    /// The unified goal list: the active goal and every queued goal.
    GoalList,
}

/// Open the goal list pane, re-pulling the queue first; the rail's goal chip and
/// `/goal list` share this one entry.
pub fn open_list(app: &mut App, client: &Arc<Client>) {
    request::queue_list(app, client, false);
    list::open(app);
}

/// Whether Ctrl+C closes the goal panel: a read-only view the keyboard is on, which hides the composer like a rail window.
pub fn closes_panel(app: &App) -> bool {
    app.focus() == Focus::Goal && read_only_panel(app)
}

/// Close a read-only goal panel; false for a form or a confirm, which keep their own keys.
pub fn close_panel(app: &mut App) -> bool {
    if !read_only_panel(app) {
        return false;
    }
    app.goal.panel = None;
    true
}

fn read_only_panel(app: &App) -> bool {
    matches!(
        app.goal.panel,
        Some(Panel::GoalList | Panel::Detail | Panel::ListDetail | Panel::QueuedDetail { .. })
    )
}

/// Run `/goal [<objective>|edit|pause|resume|clear|list]`.
pub fn command(app: &mut App, client: &Arc<Client>, args: &str) {
    let word = args.to_ascii_lowercase();
    if word == "list" {
        open_list(app, client);
        return;
    }
    if args.is_empty() || matches!(word.as_str(), "edit" | "pause" | "resume" | "clear") {
        let Some(goal) = app.goal.goal.clone() else {
            crate::ui::notice::show_sticky(app, Severity::Information, NO_GOAL);
            return;
        };
        match word.as_str() {
            "" => app.goal.panel = Some(Panel::Detail),
            "edit" => open_edit(app, &goal, Back::Close),
            "pause" => set_status(app, client, goal.goal_id.clone(), "paused"),
            "resume" => set_status(app, client, goal.goal_id.clone(), "active"),
            _ => clear(app, client, &goal, Back::Close),
        }
        return;
    }
    match app.goal.goal.clone() {
        None => request::set(app, client, request::objective_params(None, args)),
        Some(goal) if goal.status == GoalStatus::Complete => request::set(
            app,
            client,
            request::objective_params(Some(goal.goal_id), args),
        ),
        Some(goal) => confirm::confirm(
            app,
            ConfirmKind::GoalActive(args.to_owned()),
            goal.goal_id,
            Back::Close,
        ),
    }
}

fn set_status(app: &mut App, client: &Arc<Client>, goal_id: String, status: &'static str) {
    let params = GoalSetParams {
        expected_goal_id: Some(goal_id),
        status: Some(status),
        ..Default::default()
    };
    request::set(app, client, params);
}

fn open_edit(app: &mut App, goal: &PublicGoal, back: Back) {
    let form = Box::new(EditForm::new(goal, cost_budget_available(app)));
    app.goal.panel = Some(Panel::Edit { form, back });
}

/// Whether the session's model has configured prices, so the server can enforce a cost budget.
fn cost_budget_available(app: &App) -> bool {
    let picker = &app.model_picker;
    let mut models = picker.models.iter();
    models.any(|model| model.alias == picker.current_model && model.cost_budget_available)
}

/// Clear at once a goal that is done; otherwise confirm first.
fn clear(app: &mut App, client: &Arc<Client>, goal: &PublicGoal, back: Back) {
    if goal.status == GoalStatus::Complete {
        app.goal.panel = None;
        request::clear(app, client, goal.goal_id.clone());
        return;
    }
    confirm::confirm(app, ConfirmKind::Clear, goal.goal_id.clone(), back);
}

/// Run `/goal:replace <objective>`: replace the current goal.
pub fn replace_goal(app: &mut App, client: &Arc<Client>, args: &str) {
    let objective = args.trim();
    if objective.is_empty() {
        crate::ui::notice::show_sticky(
            app,
            Severity::Information,
            "Usage: /goal:replace <objective>",
        );
        return;
    }
    match app.goal.goal.clone() {
        None => request::set(app, client, request::objective_params(None, objective)),
        Some(goal) => confirm::confirm(
            app,
            ConfirmKind::Replace(objective.to_owned()),
            goal.goal_id,
            Back::Close,
        ),
    }
}

/// Run `/goal:pause:next`: arm pause-after-complete so the queued successor
/// promotes PAUSED instead of auto-starting.
pub fn pause_next(app: &mut App, client: &Arc<Client>) {
    let Some(goal) = app.goal.goal.clone() else {
        crate::ui::notice::show_sticky(app, Severity::Information, NO_GOAL);
        return;
    };
    request::set_pause_after_complete(app, client, goal.goal_id, true);
}

/// Run `/goal:verify`: run the current goal's verify command on demand.
pub fn verify(app: &mut App, client: &Arc<Client>) {
    let Some(goal) = app.goal.goal.clone() else {
        crate::ui::notice::show_sticky(app, Severity::Information, NO_GOAL);
        return;
    };
    if goal.verify_command.is_none() {
        crate::ui::notice::show_sticky(
            app,
            Severity::Information,
            "No verify command on this goal. Add one with /goal edit.",
        );
        return;
    }
    request::queue_verify(app, client, goal.goal_id);
}

/// Toggle the verify command on the goal: disabling asks first, re-enabling is direct.
pub fn toggle_verify(app: &mut App, client: &Arc<Client>, goal: &PublicGoal, back: Back) {
    if goal.verify_disabled {
        request::set_verify_disabled(app, client, goal.goal_id.clone(), false);
    } else {
        confirm::confirm(app, ConfirmKind::DisableVerify, goal.goal_id.clone(), back);
    }
}
