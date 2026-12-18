//! The active goal's detail panel: objective, usage, costs and the optional fields.

use ratatui::layout::Rect;
use ratatui::text::{Line, Span};
use ratatui::Frame;

use super::goal_panel::{
    body, detail_hints, draw_hints, frame, heading, label, objective_rows, put_line,
};
use super::{footer_gauge, goal_row, hint_line, theme};
use crate::app::App;
use crate::goal::format;
use crate::server::{GoalStatus, PublicGoal};

const BAR_CELLS: usize = 20;

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    let width = area.width.saturating_sub(4) as usize;
    let height = app.goal.goal.as_ref().map_or(0, |goal| {
        let extra = hint_line::extra(&detail_hints(goal), area.width);
        let cost = cost_lines(goal, width).len() as u16;
        let fields = extra_field_rows(goal);
        objective_rows(goal, width).len() as u16 + 8 + cost + fields + extra
    });
    let kind = super::bottom_app::Kind::Goal;
    super::bottom_app::draw(app, f, area, height, kind, draw_box);
}

fn draw_box(app: &mut App, f: &mut Frame, area: Rect) {
    draw_detail(app, f, area);
}

/// Rows the optional detail fields add below the cost lines.
fn extra_field_rows(goal: &PublicGoal) -> u16 {
    let mut rows = 0;
    if goal.completion_criterion.is_some() {
        rows += 1;
    }
    if !goal.todos.is_empty() {
        rows += 1;
    }
    if goal.status == GoalStatus::Blocked && goal.terminal_expectation.is_some() {
        rows += 1;
    }
    if let Some(evidence) = &goal.last_verify {
        // Command line + result line + up to 3 output lines.
        rows += 2;
        let output_lines = evidence.output.lines().take(3).count();
        rows += output_lines as u16;
    }
    rows
}

fn draw_detail(app: &App, f: &mut Frame, area: Rect) {
    let Some(goal) = &app.goal.goal else {
        return;
    };
    let (glyph, glyph_style) = goal_row::icon(goal.status);
    let mut title = vec![
        Span::styled(format!("{glyph} "), glyph_style),
        heading("Goal"),
        Span::styled(
            format!(" · {}", format::status_label(goal)),
            theme::muted_style(),
        ),
    ];
    if let Some(name) = &goal.name {
        title.push(Span::styled(format!(" · {name}"), theme::muted_style()));
    }
    let Some(content) = frame(f, area, title) else {
        return;
    };
    let text = theme::text(theme::foreground());
    let hints = detail_hints(goal);
    let body = body(content, &hints);
    let mut y = content.y + 1;
    for row in objective_rows(goal, content.width as usize) {
        put_line(f, body, y, Line::styled(row, text));
        y += 1;
    }
    y += 1;
    let mut tokens = vec![label("Tokens"), Span::styled(format::usage(goal), text)];
    if let Some(budget) = goal.token_budget.filter(|budget| *budget > 0) {
        gauge(&mut tokens, goal.tokens_used as f64 * 100.0 / budget as f64);
    }
    put_line(f, body, y, Line::from(tokens));
    let time = vec![
        label("Time"),
        Span::styled(format::duration(goal.time_used_seconds), text),
    ];
    put_line(f, body, y + 1, Line::from(time));
    let cost = cost_lines(goal, content.width as usize);
    let cost_count = cost.len() as u16;
    for (row, line) in cost.into_iter().enumerate() {
        put_line(f, body, y + 2 + row as u16, line);
    }
    let mut field_y = y + 2 + cost_count;
    if let Some(criterion) = &goal.completion_criterion {
        put_line(
            f,
            body,
            field_y,
            Line::from(vec![
                label("Done when"),
                Span::styled(criterion.clone(), text),
            ]),
        );
        field_y += 1;
    }
    if !goal.todos.is_empty() {
        let pending = goal.todos.iter().filter(|t| t.status != "done").count();
        let total = goal.todos.len();
        put_line(
            f,
            body,
            field_y,
            Line::from(vec![
                label("Todos"),
                Span::styled(format!("{pending}/{total} pending"), text),
            ]),
        );
        field_y += 1;
    }
    if goal.status == GoalStatus::Blocked {
        if let Some(expectation) = &goal.terminal_expectation {
            put_line(
                f,
                body,
                field_y,
                Line::from(vec![
                    label("Needs"),
                    Span::styled(expectation.clone(), text),
                ]),
            );
            field_y += 1;
        }
    }
    if let Some(evidence) = &goal.last_verify {
        let result_style = if evidence.passed {
            theme::text(theme::text_accent())
        } else {
            theme::text(theme::text_error())
        };
        let result = if evidence.timed_out {
            "timed out"
        } else if evidence.passed {
            "passed"
        } else {
            "failed"
        };
        put_line(
            f,
            body,
            field_y,
            Line::from(vec![
                label("Verify"),
                Span::styled(format!("`{}` ", evidence.command), text),
                Span::styled(result, result_style),
                Span::styled(
                    format!(" ({}ms)", evidence.duration_ms),
                    theme::muted_style(),
                ),
            ]),
        );
        field_y += 1;
        for line in evidence.output.lines().take(3) {
            put_line(
                f,
                body,
                field_y,
                Line::styled(format!("  {line}"), theme::muted_style()),
            );
            field_y += 1;
        }
    }
    draw_hints(f, content, &hints);
}

/// `Cost ~$1.42` (with its budget and gauge), then its basis note wrapped under the value and each model's share.
fn cost_lines(goal: &PublicGoal, width: usize) -> Vec<Line<'static>> {
    let Some(spent) = format::cost_spent(goal.cost.as_ref(), goal.cost_budget_usd) else {
        return Vec::new();
    };
    let text = theme::text(theme::foreground());
    let mut head = vec![label("Cost"), Span::styled(spent, text)];
    if let Some(budget) = goal.cost_budget_usd {
        let amount = goal.cost.as_ref().map_or(0.0, |cost| cost.amount_usd);
        gauge(&mut head, amount * 100.0 / budget);
    }
    let mut lines = vec![Line::from(head)];
    let Some(cost) = &goal.cost else {
        return lines;
    };
    let indent = label("");
    let value = width.saturating_sub(indent.width()).max(1);
    let note = format::cost_basis_note(cost, goal.cost_budget_usd.is_some());
    let note_style = match format::cost_budget_misses_usage(goal) {
        true => theme::text(theme::warning()),
        false => theme::muted_style(),
    };
    let note = crate::utils::text::wrap_hard(&note, value);
    let note = note.into_iter().map(|row| (row, note_style));
    let models = format::cost_model_lines(cost).into_iter();
    let rows = note.chain(models.map(|model| (model, text)));
    lines.extend(
        rows.map(|(row, style)| Line::from(vec![indent.clone(), Span::styled(row, style)])),
    );
    lines
}

/// A budget's gauge after a row's value.
fn gauge(spans: &mut Vec<Span<'static>>, percent: f64) {
    let (bar, tone) = footer_gauge::bar(percent, BAR_CELLS);
    spans.push(Span::raw("  "));
    spans.extend(super::bottom_bar_parts::spans(vec![(bar, tone)]));
}
