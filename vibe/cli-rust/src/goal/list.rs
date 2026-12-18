//! The unified goal list panel: `/goal list`, every goal as a (position/total) row.
//!
//! Row 0 is the active goal (when one exists), the rest are the queued goals;
//! a row's position is its 1-based index and the total is the row count. Keys:
//! - `j`/`k` or arrows: move the highlight, wrapping across all rows
//! - `Enter`/`v`: open the row's detail (the active goal's or a queued one's)
//! - `e`: edit the row's goal
//! - `u`/`n`: reorder a queued row up/down
//! - `d`/`Delete`: remove a queued row (with confirmation)
//! - `c`: clear the whole queue (with confirmation)
//! - `p`/`r`: pause/resume when the active row is highlighted
//! - `Esc`: close

use std::sync::Arc;

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

use super::queue_edit::QueueEditForm;
use super::{request, Back, ConfirmKind, Panel};
use crate::app::App;
use crate::option_list::{MultiAction, OptionList};
use crate::server::{Client, GoalStatus, UpcomingGoal};

/// The list's state: the highlighted row and its viewport.
#[derive(Default)]
pub struct ListState {
    pub rows: OptionList<MultiAction>,
    /// The list opened from the detail panel: Esc returns there instead of closing.
    pub from_detail: bool,
}

/// Open the unified goal list panel.
pub fn open(app: &mut App) {
    app.goal.list_state = ListState::default();
    app.goal.panel = Some(Panel::GoalList);
}

/// Open the list from the detail panel; Esc returns to the detail.
pub fn open_from_detail(app: &mut App) {
    open(app);
    app.goal.list_state.from_detail = true;
}

/// The row count: the active goal (when set) plus the queued goals.
pub fn row_count(app: &App) -> usize {
    app.goal.queue.len() + usize::from(app.goal.goal.is_some())
}

/// The `(position, total)` a row shows: 1-based over the active goal and the queue.
pub fn position(app: &App, index: usize) -> (usize, usize) {
    (index + 1, row_count(app))
}

/// Whether row `index` is the active goal's row.
pub fn is_active_row(app: &App, index: usize) -> bool {
    index == 0 && app.goal.goal.is_some()
}

/// The queued goal on row `index`, when the row is not the active goal's.
pub fn queued_at(app: &App, index: usize) -> Option<&UpcomingGoal> {
    let offset = usize::from(app.goal.goal.is_some());
    index
        .checked_sub(offset)
        .and_then(|queue_index| app.goal.queue.get(queue_index))
}

/// The queued goal with `goal_id`, when it is still queued.
pub fn queued_by_id<'a>(app: &'a App, goal_id: &str) -> Option<&'a UpcomingGoal> {
    app.goal.queue.iter().find(|goal| goal.id == goal_id)
}

/// Handle a key in the goal list panel.
pub fn handle_key(app: &mut App, client: &Arc<Client>, key: KeyEvent) {
    let plain = (key.modifiers - KeyModifiers::SHIFT).is_empty();
    let rows = row_count(app);
    let selected = app
        .goal
        .list_state
        .rows
        .selected()
        .min(rows.saturating_sub(1));
    match key.code {
        KeyCode::Esc => {
            if app.goal.list_state.from_detail {
                app.goal.list_state.from_detail = false;
                app.goal.panel = Some(Panel::Detail);
            } else {
                app.goal.panel = None;
            }
        }
        KeyCode::Up | KeyCode::Char('k') if plain => {
            app.goal.list_state.rows.step(false, rows, true, |_| true);
        }
        KeyCode::Down | KeyCode::Char('j') if plain => {
            app.goal.list_state.rows.step(true, rows, true, |_| true);
        }
        KeyCode::Enter | KeyCode::Char('v') if plain => open_detail(app, selected),
        KeyCode::Char('e') if plain => open_edit(app, selected),
        KeyCode::Char('u') if plain => reorder(app, client, selected, "up"),
        KeyCode::Char('n') if plain => reorder(app, client, selected, "down"),
        KeyCode::Char('d') | KeyCode::Delete if plain => remove(app, selected),
        KeyCode::Char('c') if plain => clear_queue(app),
        KeyCode::Char('p') if plain => pause(app, client, selected),
        KeyCode::Char('r') if plain => resume(app, client, selected),
        _ => {}
    }
}

/// Open the highlighted row's detail: the active goal's or a queued goal's.
pub(crate) fn open_detail(app: &mut App, selected: usize) {
    if is_active_row(app, selected) {
        app.goal.panel = Some(Panel::ListDetail);
    } else if let Some(goal) = queued_at(app, selected) {
        let goal_id = goal.id.clone();
        app.goal.panel = Some(Panel::QueuedDetail { goal_id });
    }
}

/// Open the highlighted row's edit form: the active goal's or a queued goal's.
fn open_edit(app: &mut App, selected: usize) {
    if is_active_row(app, selected) {
        let Some(goal) = app.goal.goal.clone() else {
            return;
        };
        super::open_edit(app, &goal, Back::GoalList);
    } else if let Some(goal) = queued_at(app, selected).cloned() {
        let form = Box::new(QueueEditForm::new(&goal, super::cost_budget_available(app)));
        app.goal.panel = Some(Panel::QueueEdit { form });
    }
}

/// Reorder a queued row; the active row has no queue position to move.
fn reorder(app: &mut App, client: &Arc<Client>, selected: usize, direction: &'static str) {
    let Some(goal_id) = queued_at(app, selected).map(|goal| goal.id.clone()) else {
        return;
    };
    request::queue_reorder(app, client, goal_id, direction);
}

/// Remove a queued row, with confirmation; the active goal is not queued.
fn remove(app: &mut App, selected: usize) {
    let Some(goal_id) = queued_at(app, selected).map(|goal| goal.id.clone()) else {
        return;
    };
    super::confirm::confirm(app, ConfirmKind::RemoveQueued, goal_id, Back::GoalList);
}

/// Clear the whole queue, with confirmation.
fn clear_queue(app: &mut App) {
    if app.goal.queue.is_empty() {
        return;
    }
    let goal_id = app
        .goal
        .goal
        .as_ref()
        .map(|goal| goal.goal_id.clone())
        .unwrap_or_default();
    super::confirm::confirm(app, ConfirmKind::ClearQueue, goal_id, Back::GoalList);
}

/// Pause the active goal when its row is highlighted; the list stays open.
fn pause(app: &mut App, client: &Arc<Client>, selected: usize) {
    if !is_active_row(app, selected) {
        return;
    }
    let Some(goal) = app.goal.goal.clone() else {
        return;
    };
    if goal.status == GoalStatus::Active {
        super::set_status(app, client, goal.goal_id, "paused");
    }
}

/// Resume the active goal when its row is highlighted and it can run again.
fn resume(app: &mut App, client: &Arc<Client>, selected: usize) {
    if !is_active_row(app, selected) {
        return;
    }
    let Some(goal) = app.goal.goal.clone() else {
        return;
    };
    if super::format::resumable(goal.status) {
        super::set_status(app, client, goal.goal_id, "active");
    }
}
