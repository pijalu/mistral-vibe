//! `/goal edit` bottom app: the objective field, the budget fields, an error line and hints.

use ratatui::layout::Rect;
use ratatui::text::{Line, Span};
use ratatui::Frame;

use super::goal_panel::{body, frame, heading, put_line};
use super::tab_cells::cells;
use super::{hint_line, theme};
use crate::app::App;
use crate::goal::edit::{Focus, OBJECTIVE_ROWS};
use crate::goal::{Back, EditForm, Panel};
use crate::hints::{action, key, Hint};

const BUDGET_PLACEHOLDER: &str = "No limit (e.g. 200k, 1.5m)";
const COST_BUDGET_PLACEHOLDER: &str = "No limit (e.g. $5, 0.50)";
const COST_BUDGET_UNAVAILABLE: &str = "Cost budgets need a model with configured prices.";

fn form(app: &mut App) -> Option<&mut EditForm> {
    match app.goal.panel.as_mut() {
        Some(Panel::Edit { form, .. }) => Some(form),
        _ => None,
    }
}

/// The edit form's back target; Esc returns there (Close means the panel closes).
fn edit_back(app: &App) -> Back {
    match &app.goal.panel {
        Some(Panel::Edit { back, .. }) => *back,
        _ => Back::Close,
    }
}

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    let width = area.width.saturating_sub(6).max(1);
    let Some(form) = form(app) else {
        return;
    };
    form.width = width;
    let rows = (form.layout().height() as usize).clamp(1, OBJECTIVE_ROWS) as u16;
    let extra = hint_line::extra(&footer(edit_back(app)), area.width);
    let kind = super::bottom_app::Kind::Goal;
    super::bottom_app::draw(app, f, area, rows + 13 + extra, kind, draw_box);
}

fn footer(back: Back) -> [Hint; 4] {
    let back_hint = match back {
        Back::Close => crate::hints::CANCEL,
        _ => crate::hints::BACK,
    };
    [
        (key::TAB, action::SWITCH_FIELD),
        (key::ENTER, action::SAVE),
        (key::CTRL_J, action::NEWLINE),
        back_hint,
    ]
}

fn draw_box(app: &mut App, f: &mut Frame, area: Rect) {
    let cursor_on = app.view.cursor_on;
    let hints = footer(edit_back(app));
    let Some(form) = form(app) else {
        return;
    };
    let Some(content) = frame(f, area, vec![heading("Edit goal")]) else {
        return;
    };
    let label = theme::muted_style();
    let x = content.x + 2;
    let body = body(content, &hints);
    put_line(f, body, content.y + 1, Line::styled("Objective", label));
    let rows = (form.layout().height() as usize).clamp(1, OBJECTIVE_ROWS);
    let objective = Rect::new(x, content.y + 2, form.width, rows as u16).intersection(body);
    draw_objective(f, form, objective, cursor_on);
    let mut y = content.y + 3 + rows as u16;
    for focus in [Focus::Tokens, Focus::Cost] {
        let (title, field, placeholder) = match focus {
            Focus::Cost => (
                "Cost budget",
                &mut form.cost_budget,
                match form.cost_budget_disabled {
                    true => COST_BUDGET_UNAVAILABLE,
                    false => COST_BUDGET_PLACEHOLDER,
                },
            ),
            _ => ("Token budget", &mut form.budget, BUDGET_PLACEHOLDER),
        };
        put_line(f, body, y, Line::styled(title, label));
        let area = Rect::new(x, y + 1, content.width.saturating_sub(2), 1);
        if area.y < body.bottom() {
            let focused = form.focus == focus;
            bar(f, content.x, area.y, focused);
            super::proxy_setup::draw_field_or_placeholder(
                f,
                area,
                field,
                placeholder,
                focused,
                cursor_on,
            );
        }
        y += 2;
    }
    fresh_context_row(
        f,
        body,
        content,
        y,
        form.focus == Focus::FreshContext,
        form.fresh_context,
    );
    y += 2;
    if let Some(error) = form.error {
        put_line(f, body, y, Line::styled(error, theme::text(theme::error())));
    }
    super::goal_panel::draw_hints(f, content, &hints);
}

/// The fresh-context toggle row: a label, then a `[x]`/`[ ]` value line.
pub(super) fn fresh_context_row(
    f: &mut Frame,
    body: Rect,
    content: Rect,
    y: u16,
    focused: bool,
    fresh_context: bool,
) {
    put_line(
        f,
        body,
        y,
        Line::styled("Fresh context", theme::muted_style()),
    );
    let row = Rect::new(content.x + 2, y + 1, content.width.saturating_sub(2), 1);
    if row.y >= body.bottom() {
        return;
    }
    bar(f, content.x, row.y, focused);
    let (mark, text) = match fresh_context {
        true => ("[x]", "yes — clean context: objective + handover only"),
        false => ("[ ]", "no — full conversation"),
    };
    let toggle_hint = if focused { "  (space toggles)" } else { "" };
    let style = if focused {
        theme::text(theme::foreground())
    } else {
        theme::muted_style()
    };
    put_line(
        f,
        body,
        row.y,
        Line::styled(format!("{mark} {text}{toggle_hint}"), style),
    );
}

/// The focus bar left of a field.
pub(super) fn bar(f: &mut Frame, x: u16, y: u16, focused: bool) {
    let color = if focused {
        theme::primary()
    } else {
        theme::popup_border()
    };
    f.buffer_mut().set_string(x, y, "▎", theme::text(color));
}

/// The wrapped objective, scrolled to keep the caret in view.
fn draw_objective(f: &mut Frame, form: &mut EditForm, area: Rect, cursor_on: bool) {
    if area.is_empty() {
        return;
    }
    let focused = form.focus == Focus::Objective;
    bar(f, area.x - 2, area.y, focused);
    let layout = form.layout();
    let top = layout.viewport_top(form.scroll, area.height as usize);
    let text = theme::on_bg::text();
    let caret = theme::fixed::input_caret(text);
    for (index, row) in layout
        .rows()
        .skip(top)
        .take(area.height as usize)
        .enumerate()
    {
        let y = area.y + index as u16;
        if index > 0 {
            bar(f, area.x - 2, y, focused);
        }
        let at = (focused && cursor_on)
            .then(|| layout.caret_in(row))
            .flatten();
        let mut spans = Vec::new();
        let mut caret_drawn = false;
        for cell in cells(row.text, row.column) {
            let on_caret = at == Some(cell.byte);
            caret_drawn |= on_caret;
            spans.push(Span::styled(
                cell.shown(),
                if on_caret { caret } else { text },
            ));
        }
        if at.is_some() && !caret_drawn {
            spans.push(Span::styled(" ", caret));
        }
        f.buffer_mut()
            .set_line(area.x, y, &Line::from(spans), area.width);
    }
    form.scroll = top;
}
