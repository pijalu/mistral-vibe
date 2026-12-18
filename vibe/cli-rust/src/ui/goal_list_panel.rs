//! The unified goal list: every goal as a (position/total) row, and a queued
//! goal's reduced detail. Row 0 is the active goal (marked ▶), the rest queued.

use ratatui::layout::Rect;
use ratatui::text::{Line, Span};
use ratatui::Frame;

use super::goal_panel::{body, draw_hints, frame, heading, label, put_line};
use super::{hint_line, list_cursor, scrollbar, theme};
use crate::app::App;
use crate::goal::{format, list, Panel};
use crate::hints::{self, action, key, Hint};
use crate::mouse::MouseTarget;
use crate::server::{GoalStatus, UpcomingGoal};

/// Rows the list shows before it scrolls.
const MAX_LIST_ROWS: usize = 10;
/// Objective rows the queued detail shows before it ellipsizes the last one.
const MAX_OBJECTIVE_ROWS: usize = 8;

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    match &app.goal.panel {
        Some(Panel::QueueEdit { .. }) => super::goal_queue_edit::draw(app, f, area),
        Some(Panel::QueuedDetail { .. }) => draw_detail_panel(app, f, area),
        _ => draw_list_panel(app, f, area),
    }
}

fn draw_list_panel(app: &mut App, f: &mut Frame, area: Rect) {
    let hints = list_hints(app);
    let rows = list::row_count(app).clamp(1, MAX_LIST_ROWS) as u16;
    let height = 4 + rows + hint_line::extra(&hints, area.width);
    let kind = super::bottom_app::Kind::Goal;
    super::bottom_app::draw(app, f, area, height, kind, move |app, f, area| {
        draw_list(app, f, area, &hints)
    });
}

fn draw_list(app: &mut App, f: &mut Frame, area: Rect, hints: &[Hint]) {
    let Some(content) = frame(f, area, vec![heading("Goals")]) else {
        return;
    };
    let body = body(content, hints);
    let total = list::row_count(app);
    if total == 0 {
        put_line(
            f,
            body,
            content.y + 1,
            Line::styled(
                "No goals: no active goal and the queue is empty.",
                theme::muted_style(),
            ),
        );
        draw_hints(f, content, hints);
        return;
    }
    let rows_area = Rect::new(
        body.x,
        body.y + 1,
        body.width,
        body.height.saturating_sub(1),
    );
    let offset = app.goal.list_state.rows.layout_rows(total, rows_area);
    crate::mouse::register_region(app, rows_area, MouseTarget::GoalList);
    let visible = usize::from(rows_area.height);
    let selected = app.goal.list_state.rows.selected();
    let text_width = rows_area.width.saturating_sub(u16::from(total > visible)) as usize;
    for (row, index) in (offset..total).take(visible).enumerate() {
        let row_rect = Rect::new(rows_area.x, rows_area.y + row as u16, rows_area.width, 1);
        let highlighted = index == selected;
        if highlighted {
            list_cursor::paint(f, row_rect);
        }
        let (style, _) = list_cursor::styles(highlighted);
        let (position, total) = list::position(app, index);
        let marker = match list::is_active_row(app, index) {
            true => "▶ ",
            false => list_cursor::BLANK,
        };
        let text = format!("{marker}{position}/{total} {}", row_objective(app, index));
        let text = crate::utils::text::ellipsize(&text, text_width.max(1));
        f.buffer_mut()
            .set_stringn(row_rect.x, row_rect.y, text, text_width, style);
    }
    if total > visible {
        let x = rows_area.right().saturating_sub(1);
        scrollbar::column(app, f, MouseTarget::GoalList, x, rows_area, total, offset);
    }
    draw_hints(f, content, hints);
}

/// The objective a row shows: the active goal's or the queued goal's.
fn row_objective(app: &App, index: usize) -> &str {
    match list::is_active_row(app, index) {
        true => app
            .goal
            .goal
            .as_ref()
            .map_or("", |goal| goal.objective.as_str()),
        false => list::queued_at(app, index).map_or("", |goal| goal.objective.as_str()),
    }
}

/// The list's footer: the keys that act on the highlighted row, then close.
fn list_hints(app: &App) -> Vec<Hint> {
    let rows = list::row_count(app);
    if rows == 0 {
        return vec![hints::CLOSE];
    }
    let selected = app.goal.list_state.rows.selected().min(rows - 1);
    let mut hints = vec![
        hints::NAVIGATE,
        (key::ENTER_V, action::VIEW),
        ("e", action::EDIT),
    ];
    if list::is_active_row(app, selected) {
        if let Some(goal) = &app.goal.goal {
            match goal.status {
                GoalStatus::Active => hints.push(("p", action::PAUSE)),
                status if format::resumable(status) => hints.push(("r", action::RESUME)),
                _ => {}
            }
        }
    } else {
        hints.push((key::U_N, action::MOVE));
        hints.push(("d", action::REMOVE));
    }
    if !app.goal.queue.is_empty() {
        hints.push(("c", action::CLEAR));
    }
    hints.push(hints::CLOSE);
    hints
}

fn draw_detail_panel(app: &mut App, f: &mut Frame, area: Rect) {
    let hints = [("e", action::EDIT), hints::BACK];
    let width = area.width.saturating_sub(4) as usize;
    let height = match detail_goal(app) {
        Some(goal) => {
            let objective = objective_rows(&goal.objective, width).len() as u16;
            let name = u16::from(goal.name.is_some());
            5 + objective + 3 + name + hint_line::extra(&hints, area.width)
        }
        None => 4 + hint_line::extra(&hints, area.width),
    };
    let kind = super::bottom_app::Kind::Goal;
    super::bottom_app::draw(app, f, area, height, kind, move |app, f, area| {
        draw_queued_detail(app, f, area, &hints)
    });
}

/// The queued goal the detail panel shows, when it is still queued.
fn detail_goal(app: &App) -> Option<UpcomingGoal> {
    let Some(Panel::QueuedDetail { goal_id }) = &app.goal.panel else {
        return None;
    };
    list::queued_by_id(app, goal_id).cloned()
}

fn draw_queued_detail(app: &mut App, f: &mut Frame, area: Rect, hints: &[Hint]) {
    let Some(goal) = detail_goal(app) else {
        let Some(content) = frame(f, area, vec![heading("Goal")]) else {
            return;
        };
        let body = body(content, hints);
        put_line(
            f,
            body,
            content.y + 1,
            Line::styled("This goal left the queue.", theme::muted_style()),
        );
        draw_hints(f, content, hints);
        return;
    };
    let index = app
        .goal
        .queue
        .iter()
        .position(|queued| queued.id == goal.id)
        .map(|queue_index| queue_index + usize::from(app.goal.goal.is_some()))
        .unwrap_or(0);
    let (position, total) = list::position(app, index);
    let title = vec![heading(&format!("Goal {position}/{total}"))];
    let Some(content) = frame(f, area, title) else {
        return;
    };
    let text = theme::text(theme::foreground());
    let body = body(content, hints);
    let mut y = content.y + 1;
    for row in objective_rows(&goal.objective, content.width as usize) {
        put_line(f, body, y, Line::styled(row, text));
        y += 1;
    }
    y += 1;
    let muted = theme::muted_style();
    let budget = goal.token_budget.map_or_else(
        || Span::styled("no limit", muted),
        |budget| Span::styled(format::budget_text(Some(budget)), text),
    );
    put_line(f, body, y, Line::from(vec![label("Tokens"), budget]));
    let cost = goal.cost_budget_usd.map_or_else(
        || Span::styled("no limit", muted),
        |budget| Span::styled(format::cost_budget_text(Some(budget)), text),
    );
    put_line(f, body, y + 1, Line::from(vec![label("Cost"), cost]));
    let handover = goal.handover.as_ref().map_or_else(
        || Span::styled("none", muted),
        |handover| Span::styled(handover.clone(), text),
    );
    put_line(
        f,
        body,
        y + 2,
        Line::from(vec![label("Handover"), handover]),
    );
    if let Some(name) = &goal.name {
        put_line(
            f,
            body,
            y + 3,
            Line::from(vec![label("Name"), Span::styled(name.clone(), text)]),
        );
    }
    draw_hints(f, content, hints);
}

/// The objective wrapped to `width`, its last shown row ellipsized past the cap.
fn objective_rows(objective: &str, width: usize) -> Vec<String> {
    let text = crate::utils::text::multi_line(objective);
    let mut rows = crate::utils::text::wrap_hard(&text, width.max(1));
    if rows.len() > MAX_OBJECTIVE_ROWS {
        rows.truncate(MAX_OBJECTIVE_ROWS);
        let last = format!("{} …", rows[MAX_OBJECTIVE_ROWS - 1]);
        rows[MAX_OBJECTIVE_ROWS - 1] = crate::utils::text::ellipsize(&last, width);
    }
    rows
}
