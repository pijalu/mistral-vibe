//! `/goal` bottom app: the panel dispatch, the shared frame, and the confirmations.

use ratatui::layout::Rect;
use ratatui::style::Modifier;
use ratatui::text::{Line, Span};
use ratatui::Frame;

use super::theme::{self, on_bg};
use super::{hint_line, list_cursor, popup_box};
use crate::app::App;
use crate::goal::{format, Back, Confirm, Panel};
use crate::hints::{self, action, Hint};
use crate::mouse::MouseTarget;
use crate::server::{GoalStatus, PublicGoal};

/// Objective rows the detail panel shows before it ellipsizes the last one.
const MAX_OBJECTIVE_ROWS: usize = 8;

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    match &app.goal.panel {
        Some(Panel::Edit { .. }) => super::goal_edit::draw(app, f, area),
        Some(Panel::Detail | Panel::ListDetail) => super::goal_detail::draw(app, f, area),
        Some(Panel::GoalList | Panel::QueuedDetail { .. } | Panel::QueueEdit { .. }) => {
            super::goal_list_panel::draw(app, f, area)
        }
        Some(Panel::Confirm(_)) => draw_confirm_panel(app, f, area),
        None => {}
    }
}

/// Paint the bordered box every goal panel uses, with its title; the content rectangle.
pub(super) fn frame(f: &mut Frame, area: Rect, title: Vec<Span<'static>>) -> Option<Rect> {
    if area.height < 4 || area.width < 8 {
        return None;
    }
    popup_box::frame(f, area, on_bg::popup_border());
    let content = super::bottom_app::content(area);
    f.buffer_mut()
        .set_line(content.x, content.y, &Line::from(title), content.width);
    Some(content)
}

pub(super) fn heading(text: &str) -> Span<'static> {
    Span::styled(
        text.to_owned(),
        theme::text(theme::primary()).add_modifier(Modifier::BOLD),
    )
}

/// The content above the hint rows, which clips every other line in a short terminal.
pub(super) fn body(content: Rect, hints: &[Hint]) -> Rect {
    Rect {
        height: content
            .height
            .saturating_sub(hint_line::height(hints, content.width)),
        ..content
    }
}

/// The hints wrapped along the bottom of the content.
pub(super) fn draw_hints(f: &mut Frame, content: Rect, hints: &[Hint]) {
    let bottom = content.bottom().saturating_sub(1);
    hint_line::draw_above(f, content.x, bottom, content.width, hints);
}

/// Paint `line` at row `y` of `body`, or nothing when `y` falls below it.
pub(super) fn put_line(f: &mut Frame, body: Rect, y: u16, line: Line) {
    if y < body.bottom() {
        f.buffer_mut().set_line(body.x, y, &line, body.width);
    }
}

pub(super) fn label(text: &str) -> Span<'static> {
    Span::styled(format!("{text:<8}"), theme::muted_style())
}

fn confirm_hints(back: Back) -> [Hint; 3] {
    let back_hint = match back {
        Back::Close => hints::CANCEL,
        Back::Detail | Back::ListDetail | Back::GoalList => hints::BACK,
    };
    [hints::NAVIGATE, hints::SELECT, back_hint]
}

fn draw_confirm_panel(app: &mut App, f: &mut Frame, area: Rect) {
    let height = match &app.goal.panel {
        Some(Panel::Confirm(confirm)) => {
            7 + confirm.kind.options().len() as u16
                + hint_line::extra(&confirm_hints(confirm.back), area.width)
        }
        _ => 0,
    };
    let kind = super::bottom_app::Kind::Goal;
    super::bottom_app::draw(app, f, area, height, kind, draw_box);
}

fn draw_box(app: &mut App, f: &mut Frame, area: Rect) {
    if let Some(Panel::Confirm(confirm)) = &app.goal.panel {
        draw_confirm(app, f, area, confirm.back);
    }
}

fn draw_confirm(app: &mut App, f: &mut Frame, area: Rect, back: Back) {
    let Some(Panel::Confirm(Confirm { kind, .. })) = &app.goal.panel else {
        return;
    };
    let (title, question, _) = kind.text();
    let labels = kind.options();
    let Some(content) = frame(f, area, vec![heading(title)]) else {
        return;
    };
    let footer = confirm_hints(back);
    let body = body(content, &footer);
    let question = Line::styled(question, theme::text(theme::foreground()));
    put_line(f, body, content.y + 1, question);
    let options = Rect::new(
        content.x + 1,
        content.y + 3,
        content.width.saturating_sub(2),
        labels.len() as u16,
    )
    .intersection(body);
    let scroll = app.goal.list.layout_rows(labels.len(), options);
    crate::mouse::register_region(app, options, MouseTarget::GoalConfirm);
    let shown = labels.iter().enumerate().skip(scroll);
    for (row_y, (index, label)) in (options.y..options.bottom()).zip(shown) {
        let row = Rect::new(options.x, row_y, options.width, 1);
        let highlighted = index == app.goal.list.selected();
        if highlighted {
            list_cursor::paint(f, row);
        }
        let (style, _) = list_cursor::styles(highlighted);
        f.buffer_mut()
            .set_stringn(row.x + 2, row.y, *label, row.width as usize, style);
    }
    draw_hints(f, content, &footer);
}

/// The objective wrapped to `width`, its last shown row ellipsized past the cap.
pub(crate) fn objective_rows(goal: &PublicGoal, width: usize) -> Vec<String> {
    let text = crate::utils::text::multi_line(&goal.objective);
    let mut rows = crate::utils::text::wrap_hard(&text, width.max(1));
    if rows.len() > MAX_OBJECTIVE_ROWS {
        rows.truncate(MAX_OBJECTIVE_ROWS);
        let last = format!("{} …", rows[MAX_OBJECTIVE_ROWS - 1]);
        rows[MAX_OBJECTIVE_ROWS - 1] = crate::utils::text::ellipsize(&last, width);
    }
    rows
}

/// `p` pauses a running goal and resumes a stopped one; it is hidden when neither applies.
pub(crate) fn detail_hints(goal: &PublicGoal) -> Vec<Hint> {
    let toggle = match goal.status {
        GoalStatus::Active => Some(("p", action::PAUSE)),
        status if format::resumable(status) => Some(("p", action::RESUME)),
        _ => None,
    };
    let mut list: Vec<Hint> = toggle.into_iter().collect();
    list.extend([
        ("e", action::EDIT),
        ("c", action::CLEAR),
        ("l", action::QUEUE_LIST),
    ]);
    if goal.verify_command.is_some() {
        let label = if goal.verify_disabled {
            action::ENABLE_VERIFY
        } else {
            action::DISABLE_VERIFY
        };
        list.push(("v", label));
    }
    list.push(hints::CLOSE);
    list
}
