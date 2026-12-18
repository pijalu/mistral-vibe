//! Push-triggered queue refresh: patch id changes, adopt pruning, the starting chip state.

use serde_json::json;
use vibe_rs::app::App;
use vibe_rs::goal;
use vibe_rs::server::{PublicGoal, UpcomingGoal};

fn goal_json(id: &str, status: &str, time_used_seconds: u64) -> serde_json::Value {
    json!({
        "goalId": id, "revision": 1, "objective": "Ship it", "status": status,
        "timeUsedSeconds": time_used_seconds,
    })
}

fn goal(id: &str, status: &str, time_used_seconds: u64) -> PublicGoal {
    serde_json::from_value(goal_json(id, status, time_used_seconds)).unwrap()
}

fn upcoming(id: &str) -> UpcomingGoal {
    serde_json::from_value(json!({"id": id, "objective": "Queued"})).unwrap()
}

fn patch(app: &mut App, op: serde_json::Value) -> bool {
    goal::track_patch(app, &json!({"sessionId": "s", "patch": [op]}))
}

#[test]
fn a_patch_reports_only_an_active_goal_id_change() {
    let mut app = App::default();
    app.session.session_id = Some("s".into());
    // No goal yet: setting one moves the id from none.
    assert!(patch(
        &mut app,
        json!({"op": "add", "path": "/goal", "value": goal_json("g-1", "active", 0)})
    ));
    // A status change keeps the id: no promotion.
    assert!(!patch(
        &mut app,
        json!({"op": "replace", "path": "/goal/status", "value": "paused"})
    ));
    // A different id is a promotion; clearing moves the id to none.
    assert!(patch(
        &mut app,
        json!({"op": "add", "path": "/goal", "value": goal_json("g-2", "active", 0)})
    ));
    assert!(patch(&mut app, json!({"op": "remove", "path": "/goal"})));
}

#[test]
fn another_sessions_patch_reports_no_change() {
    let mut app = App::default();
    app.session.session_id = Some("mine".into());
    assert!(!goal::track_patch(
        &mut app,
        &json!({"sessionId": "theirs", "patch": [
            {"op": "add", "path": "/goal", "value": goal_json("g-1", "active", 0)}
        ]})
    ));
}

#[test]
fn adopting_the_active_goal_drops_it_from_the_cached_queue() {
    let mut app = App::default();
    app.goal.queue = vec![upcoming("g-1"), upcoming("g-2")];
    goal::adopt(&mut app, Some(Box::new(goal("g-1", "active", 0))), false);
    assert_eq!(app.goal.queue.len(), 1, "the promoted goal left the cache");
    assert_eq!(app.goal.queue[0].id, "g-2");
    // A goal the cache never held leaves the queue alone.
    goal::adopt(&mut app, Some(Box::new(goal("g-3", "active", 0))), false);
    assert_eq!(app.goal.queue.len(), 1);
    // No goal clears the cache.
    goal::adopt(&mut app, None, false);
    assert!(app.goal.queue.is_empty());
}

#[test]
fn a_goal_with_no_time_and_no_turn_is_starting() {
    let mut app = App::default();
    assert!(!goal::starting(&app));
    app.goal.goal = Some(goal("g-1", "active", 240));
    assert!(!goal::starting(&app), "a goal with time behind it runs");
    app.goal.goal = Some(goal("g-1", "active", 0));
    assert!(goal::starting(&app), "no turn and no time yet");
    app.set_active_turn(Some("t-1".into()));
    assert!(!goal::starting(&app), "a turn runs it now");
    app.set_active_turn(None);
    assert!(goal::starting(&app), "between turns with no time yet");
    app.goal.goal = Some(goal("g-1", "paused", 0));
    assert!(!goal::starting(&app), "only an active goal starts");
}
