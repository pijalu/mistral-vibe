//! The queued-goal edit form of the goal list: objective, budgets and handover
//! as four single-line fields, saved through `goal/queue/update`.

use ratatui::layout::Rect;
use ratatui::text::Line;
use ratatui::Frame;

use super::goal_panel::{body, draw_hints, frame, heading, put_line};
use super::{hint_line, theme};
use crate::app::App;
use crate::goal::queue_edit::{Focus, QueueEditForm};
use crate::goal::Panel;
use crate::hints::{action, key, Hint};

const BUDGET_PLACEHOLDER: &str = "No limit (e.g. 200k, 1.5m)";
const COST_BUDGET_PLACEHOLDER: &str = "No limit (e.g. $5, 0.50)";
const COST_BUDGET_UNAVAILABLE: &str = "Cost budgets need a model with configured prices.";
const HANDOVER_PLACEHOLDER: &str = "Notes for when this goal starts (optional)";

fn form(app: &mut App) -> Option<&mut QueueEditForm> {
    match app.goal.panel.as_mut() {
        Some(Panel::QueueEdit { form }) => Some(form),
        _ => None,
    }
}

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    let extra = hint_line::extra(&footer(), area.width);
    let kind = super::bottom_app::Kind::Goal;
    super::bottom_app::draw(app, f, area, 15 + extra, kind, draw_box);
}

fn footer() -> [Hint; 3] {
    [
        (key::TAB, action::SWITCH_FIELD),
        (key::ENTER, action::SAVE),
        crate::hints::BACK,
    ]
}

fn draw_box(app: &mut App, f: &mut Frame, area: Rect) {
    let cursor_on = app.view.cursor_on;
    let Some(form) = form(app) else {
        return;
    };
    let Some(content) = frame(f, area, vec![heading("Edit queued goal")]) else {
        return;
    };
    let hints = footer();
    let body = body(content, &hints);
    let focus = form.focus;
    let error = form.error;
    let cost_placeholder = match form.cost_budget_disabled {
        true => COST_BUDGET_UNAVAILABLE,
        false => COST_BUDGET_PLACEHOLDER,
    };
    let fields = [
        (Focus::Objective, "Objective", &mut form.objective, ""),
        (
            Focus::Tokens,
            "Token budget",
            &mut form.budget,
            BUDGET_PLACEHOLDER,
        ),
        (
            Focus::Cost,
            "Cost budget",
            &mut form.cost_budget,
            cost_placeholder,
        ),
        (
            Focus::Handover,
            "Handover",
            &mut form.handover,
            HANDOVER_PLACEHOLDER,
        ),
    ];
    let mut y = content.y + 1;
    for (field_focus, title, field, placeholder) in fields {
        put_line(f, body, y, Line::styled(title, theme::muted_style()));
        let field_area = Rect::new(content.x + 2, y + 1, content.width.saturating_sub(2), 1);
        if field_area.y < body.bottom() {
            let focused = focus == field_focus;
            super::goal_edit::bar(f, content.x, field_area.y, focused);
            super::proxy_setup::draw_field_or_placeholder(
                f,
                field_area,
                field,
                placeholder,
                focused,
                cursor_on,
            );
        }
        y += 2;
    }
    super::goal_edit::fresh_context_row(
        f,
        body,
        content,
        y,
        focus == Focus::FreshContext,
        form.fresh_context,
    );
    y += 2;
    if let Some(error) = error {
        put_line(f, body, y, Line::styled(error, theme::text(theme::error())));
    }
    draw_hints(f, content, &hints);
}
