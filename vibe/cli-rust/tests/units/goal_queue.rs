//! Goal queue events: list and update replace the cache, clear empties it, reorder moves the highlight.

use serde_json::json;
use vibe_rs::app::App;
use vibe_rs::goal::{self, Event};
use vibe_rs::server::{PublicGoal, UpcomingGoal};

fn goal(objective: &str) -> PublicGoal {
    serde_json::from_value(json!({
        "goalId": "goal-1", "revision": 1, "objective": objective, "status": "active",
    }))
    .unwrap()
}

fn upcoming(id: &str, objective: &str) -> UpcomingGoal {
    serde_json::from_value(json!({"id": id, "objective": objective})).unwrap()
}

fn notice_text(app: &App) -> String {
    app.overlays
        .notice
        .as_ref()
        .map(|n| n.text.clone())
        .unwrap_or_default()
}

fn selected(app: &App) -> usize {
    app.goal.list_state.rows.selected()
}

#[test]
fn a_cleared_queue_empties_the_cache_not_the_removed_goals() {
    let mut app = App::default();
    app.goal.queue = vec![
        upcoming("q-1", "Write the docs"),
        upcoming("q-2", "Fix the bug"),
    ];
    app.goal.list_state.rows.select(1);
    // The server returns the REMOVED goals in `cleared`; the queue is now empty.
    goal::apply_event(&mut app, Event::QueueCleared);
    assert!(
        app.goal.queue.is_empty(),
        "the queue is empty after a clear"
    );
    assert_eq!(selected(&app), 0, "the selection resets");
}

#[test]
fn a_queue_list_replaces_the_cache_without_a_notice() {
    let mut app = App::default();
    let queue = vec![
        upcoming("q-1", "Write the docs"),
        upcoming("q-2", "Fix the bug"),
    ];
    goal::apply_event(&mut app, Event::QueueList(queue));
    assert_eq!(app.goal.queue.len(), 2);
    assert_eq!(app.goal.queue[0].objective, "Write the docs");
    assert!(
        app.overlays.notice.is_none(),
        "the list opens a panel, not a notice"
    );
}

#[test]
fn a_queue_update_replaces_the_cache() {
    let mut app = App::default();
    app.goal.queue = vec![upcoming("q-1", "Fix the bug")];
    let edited = vec![upcoming("q-1", "Fix the bug now")];
    goal::apply_event(&mut app, Event::QueueUpdated(edited));
    assert_eq!(app.goal.queue[0].objective, "Fix the bug now");
}

#[test]
fn a_reorder_moves_the_selection_with_the_item() {
    let mut app = App::default();
    app.goal.goal = Some(goal("Ship it"));
    app.goal.queue = vec![
        upcoming("q-1", "A"),
        upcoming("q-2", "B"),
        upcoming("q-3", "C"),
    ];
    // Row 2 is the queued "B" (row 0 is the active goal).
    app.goal.list_state.rows.select(2);
    // Moving "B" down: it lands on row 3, and the selection follows it.
    let reordered = vec![
        upcoming("q-1", "A"),
        upcoming("q-3", "C"),
        upcoming("q-2", "B"),
    ];
    goal::apply_event(&mut app, Event::QueueReordered(reordered, true));
    assert_eq!(selected(&app), 3, "the selection followed the item down");
    // Moving up from row 3 lands on row 2.
    let reordered = vec![
        upcoming("q-1", "A"),
        upcoming("q-2", "B"),
        upcoming("q-3", "C"),
    ];
    goal::apply_event(&mut app, Event::QueueReordered(reordered, false));
    assert_eq!(selected(&app), 2, "the selection followed the item up");
}

#[test]
fn a_remove_clamps_the_selection_to_the_new_row_count() {
    let mut app = App::default();
    app.goal.goal = Some(goal("Ship it"));
    app.goal.queue = vec![
        upcoming("q-1", "A"),
        upcoming("q-2", "B"),
        upcoming("q-3", "C"),
    ];
    app.goal.list_state.rows.select(3);
    // Removing the last queued goal leaves three rows; the selection clamps to row 2.
    let remaining = vec![upcoming("q-1", "A"), upcoming("q-2", "B")];
    goal::apply_event(&mut app, Event::QueueList(remaining));
    assert_eq!(selected(&app), 2, "the selection clamps");
}

#[test]
fn a_malformed_success_response_shows_a_warning() {
    let mut app = App::default();
    goal::apply_event(
        &mut app,
        Event::Failed(
            vibe_rs::app::Severity::Warning,
            goal::event::BAD_RESPONSE.to_owned(),
            None,
        ),
    );
    let text = notice_text(&app);
    assert!(
        text.contains("Unexpected server response"),
        "the bad-response notice: {text}"
    );
}
