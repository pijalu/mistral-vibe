//! Goal panel keys and paste, and the resume prompt's digits.

use std::sync::Arc;

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

use super::queue_edit::QueueEditForm;
use super::{format, request, Back, Panel};
use crate::app::App;
use crate::chat_input::Action;
use crate::server::{Client, GoalStatus};

/// Keys of the open goal panel.
pub fn handle_key(app: &mut App, client: &Arc<Client>, key: KeyEvent) {
    let plain = (key.modifiers - KeyModifiers::SHIFT).is_empty();
    match app.goal.panel.as_mut() {
        None => {}
        Some(Panel::Detail) => detail_key(app, client, key, plain, false),
        Some(Panel::ListDetail) => detail_key(app, client, key, plain, true),
        Some(Panel::Edit { form, .. }) => match key.code {
            KeyCode::Esc => back(app),
            KeyCode::Tab => form.switch_field(false),
            KeyCode::BackTab => form.switch_field(true),
            KeyCode::Enter if key.modifiers.is_empty() => save(app, client),
            _ => form.edit(&key),
        },
        Some(Panel::QueueEdit { form }) => match key.code {
            KeyCode::Esc => back(app),
            KeyCode::Tab => form.switch_field(false),
            KeyCode::BackTab => form.switch_field(true),
            KeyCode::Enter if key.modifiers.is_empty() => save_queue_edit(app, client),
            _ => form.edit(&key),
        },
        Some(Panel::Confirm(_)) => match key.code {
            KeyCode::Esc => back(app),
            KeyCode::Up | KeyCode::Char('k') if plain => super::step(app, false),
            KeyCode::Down | KeyCode::Char('j') if plain => super::step(app, true),
            KeyCode::Enter => super::choose(app, client),
            _ => {}
        },
        Some(Panel::GoalList) => super::list::handle_key(app, client, key),
        Some(Panel::QueuedDetail { goal_id }) => {
            let goal_id = goal_id.clone();
            queued_detail_key(app, key, plain, &goal_id);
        }
    }
}

/// The active goal's detail keys; `from_list` says Esc and the sub-panels return to the list.
fn detail_key(app: &mut App, client: &Arc<Client>, key: KeyEvent, plain: bool, from_list: bool) {
    let Some(goal) = app.goal.goal.clone() else {
        app.goal.panel = None;
        return;
    };
    let back_target = match from_list {
        true => Back::ListDetail,
        false => Back::Detail,
    };
    let escape = || match from_list {
        true => Some(Panel::GoalList),
        false => None,
    };
    match key.code {
        KeyCode::Esc => app.goal.panel = escape(),
        KeyCode::Char('p') if plain && goal.status == GoalStatus::Active => {
            app.goal.panel = escape();
            super::set_status(app, client, goal.goal_id.clone(), "paused");
        }
        KeyCode::Char('p') if plain && format::resumable(goal.status) => {
            app.goal.panel = escape();
            super::set_status(app, client, goal.goal_id.clone(), "active");
        }
        KeyCode::Char('e') if plain => super::open_edit(app, &goal, back_target),
        KeyCode::Char('c') if plain => super::clear(app, client, &goal, back_target),
        KeyCode::Char('l') if plain => {
            if from_list {
                app.goal.panel = Some(Panel::GoalList);
            } else {
                request::queue_list(app, client, false);
                super::list::open_from_detail(app);
            }
        }
        KeyCode::Char('v') if plain && goal.verify_command.is_some() => {
            super::toggle_verify(app, client, &goal, back_target);
        }
        _ => {}
    }
}

/// A queued goal's detail keys: Esc returns to the list, `e` edits the goal.
fn queued_detail_key(app: &mut App, key: KeyEvent, plain: bool, goal_id: &str) {
    match key.code {
        KeyCode::Esc => app.goal.panel = Some(Panel::GoalList),
        KeyCode::Char('e') if plain => {
            let form = super::list::queued_by_id(app, goal_id)
                .map(|goal| QueueEditForm::new(goal, super::cost_budget_available(app)));
            app.goal.panel = match form {
                Some(form) => Some(Panel::QueueEdit {
                    form: Box::new(form),
                }),
                // The goal left the queue meanwhile: back to the list.
                None => Some(Panel::GoalList),
            };
        }
        _ => {}
    }
}

/// Esc: a nested panel goes back to where it opened from, a top-level one closes.
fn back(app: &mut App) {
    app.goal.panel = match &app.goal.panel {
        Some(Panel::Edit { back, .. }) => back.panel(),
        Some(Panel::Confirm(confirm)) => confirm.back.panel(),
        Some(Panel::ListDetail) => Some(Panel::GoalList),
        Some(Panel::QueueEdit { .. } | Panel::QueuedDetail { .. }) => Some(Panel::GoalList),
        _ => None,
    };
}

/// Send the edit; the form closes, and comes back with what was typed if the server rejects it.
fn save(app: &mut App, client: &Arc<Client>) {
    let Some(Panel::Edit { form, .. }) = app.goal.panel.as_mut() else {
        return;
    };
    match form.params() {
        Ok(params) => {
            let panel = app.goal.panel.take();
            request::send_set(app, client, params, panel);
        }
        Err(error) => form.error = Some(error),
    }
}

/// Send the queued goal's edit through `goal/queue/update`; the form reopens on a rejection.
fn save_queue_edit(app: &mut App, client: &Arc<Client>) {
    let Some(Panel::QueueEdit { form }) = app.goal.panel.as_mut() else {
        return;
    };
    match form.params() {
        Ok(params) => {
            let panel = app.goal.panel.take();
            request::queue_update(app, client, params, panel);
        }
        Err(error) => form.error = Some(error),
    }
}

/// Paste into the focused edit field; a budget keeps the first line only.
pub fn paste(app: &mut App, text: &str) {
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    match app.goal.panel.as_mut() {
        Some(Panel::Edit { form, .. }) => {
            let text = match form.focus {
                super::edit::Focus::Objective => text,
                _ => text.lines().next().unwrap_or_default().to_owned(),
            };
            for c in text.chars() {
                form.apply(Action::Insert(c));
            }
        }
        // Every queued-edit field is single-line: the first line only.
        Some(Panel::QueueEdit { form }) => {
            let text = text.lines().next().unwrap_or_default().to_owned();
            for c in text.chars() {
                form.apply(Action::Insert(c));
            }
        }
        _ => {}
    }
}

/// Whether `key` answers the resume prompt: `1`/`2` while the composer is empty.
pub fn is_prompt_key(app: &App, key: &KeyEvent) -> bool {
    app.goal.resume_prompt
        && key.modifiers.is_empty()
        && matches!(key.code, KeyCode::Char('1' | '2'))
        && app.chat_input.full_text().is_empty()
}

/// Answer the resume prompt with `key`; true when consumed.
pub fn handle_prompt_key(app: &mut App, client: &Arc<Client>, key: &KeyEvent) -> bool {
    if !is_prompt_key(app, key) {
        return false;
    }
    app.goal.resume_prompt = false;
    if key.code == KeyCode::Char('1') {
        if let Some(goal) = app.goal.goal.clone() {
            super::set_status(app, client, goal.goal_id, "active");
        }
    }
    true
}
