//! The unified goal list: the row model, position math, key handling and the queued edit form.

use crossterm::event::KeyCode;
use serde_json::json;
use vibe_rs::app::App;
use vibe_rs::goal::queue_edit::Focus;
use vibe_rs::goal::{self, list, Back, Panel, QueueEditForm};
use vibe_rs::server::{PublicGoal, UpcomingGoal};
use vibe_rs::ui;

use crate::support::wired::Wired;
use crate::support::{click, key, render, rows, stub};

fn goal(objective: &str) -> PublicGoal {
    serde_json::from_value(json!({
        "goalId": "goal-1", "revision": 1, "objective": objective, "status": "active",
    }))
    .unwrap()
}

fn upcoming(id: &str, objective: &str) -> UpcomingGoal {
    serde_json::from_value(json!({"id": id, "objective": objective})).unwrap()
}

/// An app with an active goal and two queued goals, the list panel open.
fn list_app() -> App {
    let mut app = App::default();
    app.goal.goal = Some(goal("Ship it"));
    app.goal.queue = vec![
        upcoming("q-1", "Write the docs"),
        upcoming("q-2", "Fix the bug"),
    ];
    list::open(&mut app);
    app
}

fn selected(app: &App) -> usize {
    app.goal.list_state.rows.selected()
}

fn press_goal(app: &mut App, code: KeyCode) {
    goal::handle_key(app, &stub(), key(code));
}

#[test]
fn the_row_model_counts_the_active_goal_then_the_queue() {
    let mut app = list_app();
    assert_eq!(list::row_count(&app), 3);
    assert!(list::is_active_row(&app, 0));
    assert!(!list::is_active_row(&app, 1));
    assert!(
        list::queued_at(&app, 0).is_none(),
        "row 0 is the active goal"
    );
    assert_eq!(list::queued_at(&app, 1).map(|g| g.id.as_str()), Some("q-1"));
    assert_eq!(list::queued_at(&app, 2).map(|g| g.id.as_str()), Some("q-2"));
    assert_eq!(list::position(&app, 0), (1, 3));
    assert_eq!(list::position(&app, 2), (3, 3));
    // Without an active goal the queued goals take the positions from 1.
    app.goal.goal = None;
    assert_eq!(list::row_count(&app), 2);
    assert!(!list::is_active_row(&app, 0));
    assert_eq!(list::queued_at(&app, 0).map(|g| g.id.as_str()), Some("q-1"));
    assert_eq!(list::position(&app, 0), (1, 2));
    assert_eq!(list::position(&app, 1), (2, 2));
}

#[test]
fn j_k_navigate_across_all_rows_with_wrap() {
    let mut app = list_app();
    assert_eq!(selected(&app), 0);
    press_goal(&mut app, KeyCode::Char('j'));
    assert_eq!(selected(&app), 1);
    press_goal(&mut app, KeyCode::Down);
    assert_eq!(selected(&app), 2);
    press_goal(&mut app, KeyCode::Char('j'));
    assert_eq!(selected(&app), 0, "j wraps past the last row to the top");
    press_goal(&mut app, KeyCode::Char('k'));
    assert_eq!(
        selected(&app),
        2,
        "k wraps past the first row to the bottom"
    );
    press_goal(&mut app, KeyCode::Up);
    assert_eq!(selected(&app), 1);
}

#[test]
fn enter_opens_the_active_rows_detail_and_a_queued_rows_detail() {
    let mut app = list_app();
    press_goal(&mut app, KeyCode::Enter);
    assert!(matches!(app.goal.panel, Some(Panel::ListDetail)));
    // Esc from the detail returns to the list, which Esc then closes.
    press_goal(&mut app, KeyCode::Esc);
    assert!(matches!(app.goal.panel, Some(Panel::GoalList)));
    press_goal(&mut app, KeyCode::Char('j'));
    press_goal(&mut app, KeyCode::Enter);
    assert!(matches!(&app.goal.panel, Some(Panel::QueuedDetail { goal_id }) if goal_id == "q-1"));
    press_goal(&mut app, KeyCode::Esc);
    assert!(matches!(app.goal.panel, Some(Panel::GoalList)));
    press_goal(&mut app, KeyCode::Esc);
    assert!(app.goal.panel.is_none());
}

#[test]
fn e_opens_the_matching_edit_form_for_the_row() {
    let mut app = list_app();
    press_goal(&mut app, KeyCode::Char('e'));
    assert!(
        matches!(
            &app.goal.panel,
            Some(Panel::Edit {
                back: Back::GoalList,
                ..
            })
        ),
        "the active row reuses the goal edit form, back to the list"
    );
    press_goal(&mut app, KeyCode::Esc);
    assert!(matches!(app.goal.panel, Some(Panel::GoalList)));
    press_goal(&mut app, KeyCode::Char('j'));
    press_goal(&mut app, KeyCode::Char('e'));
    assert!(matches!(&app.goal.panel, Some(Panel::QueueEdit { form }) if form.goal_id == "q-1"));
    press_goal(&mut app, KeyCode::Esc);
    assert!(matches!(app.goal.panel, Some(Panel::GoalList)));
}

#[test]
fn d_remove_and_c_clear_ask_first_and_only_for_queued_rows() {
    let mut app = list_app();
    press_goal(&mut app, KeyCode::Char('d'));
    assert!(
        matches!(app.goal.panel, Some(Panel::GoalList)),
        "the active row is not queued: nothing to remove"
    );
    press_goal(&mut app, KeyCode::Char('j'));
    press_goal(&mut app, KeyCode::Char('d'));
    assert!(
        matches!(&app.goal.panel, Some(Panel::Confirm(c)) if c.goal_id == "q-1"),
        "a queued row asks before removing"
    );
    press_goal(&mut app, KeyCode::Esc);
    assert!(matches!(app.goal.panel, Some(Panel::GoalList)));
    press_goal(&mut app, KeyCode::Char('c'));
    assert!(
        matches!(&app.goal.panel, Some(Panel::Confirm(_))),
        "clear asks"
    );
    // An empty queue has nothing to clear.
    let mut empty = App::default();
    empty.goal.goal = Some(goal("Ship it"));
    list::open(&mut empty);
    press_goal(&mut empty, KeyCode::Char('c'));
    assert!(matches!(empty.goal.panel, Some(Panel::GoalList)));
}

#[tokio::test]
async fn u_reorders_only_a_queued_row() {
    let mut wired = Wired::ready();
    wired.app.goal.goal = Some(goal("Ship it"));
    wired.app.goal.queue = vec![upcoming("q-1", "A"), upcoming("q-2", "B")];
    list::open(&mut wired.app);
    // The active row has no queue position: no request.
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('u')));
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('j')));
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('u')));
    let request = wired.next_frame().await;
    assert_eq!(request["method"], "goal/queue/reorder");
    assert_eq!(request["params"]["goalId"], "q-1");
    assert_eq!(request["params"]["direction"], "up");
}

#[tokio::test]
async fn p_pauses_only_the_active_row() {
    let mut wired = Wired::ready();
    wired.app.goal.goal = Some(goal("Ship it"));
    wired.app.goal.queue = vec![upcoming("q-1", "A")];
    list::open(&mut wired.app);
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('j')));
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('p')));
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('k')));
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('p')));
    let request = wired.next_frame().await;
    assert_eq!(request["method"], "goal/set");
    assert_eq!(request["params"]["expectedGoalId"], "goal-1");
    assert_eq!(request["params"]["status"], "paused");
    assert!(
        matches!(wired.app.goal.panel, Some(Panel::GoalList)),
        "the list stays open"
    );
}

#[tokio::test]
async fn saving_a_queued_edit_sends_goal_queue_update() {
    let mut wired = Wired::ready();
    wired.app.goal.goal = Some(goal("Ship it"));
    wired.app.goal.queue = vec![upcoming("q-2", "Fix the bug")];
    list::open(&mut wired.app);
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('j')));
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char('e')));
    for c in " now".chars() {
        goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Char(c)));
    }
    goal::handle_key(&mut wired.app, &wired.client, key(KeyCode::Enter));
    let request = wired.next_frame().await;
    assert_eq!(request["method"], "goal/queue/update");
    assert_eq!(request["params"]["goalId"], "q-2");
    assert_eq!(request["params"]["objective"], "Fix the bug now");
    // An untouched budget field sends its parsed value; no cost budget or handover changed.
    assert_eq!(request["params"]["tokenBudget"], json!(null));
    assert!(request["params"].get("costBudgetUsd").is_none());
    assert!(request["params"].get("handover").is_none());
}

#[test]
fn the_queue_edit_form_validates_and_sends_only_changes() {
    let mut form = QueueEditForm::new(&upcoming("q-1", "Fix the bug"), true);
    // An empty objective is refused in place.
    form.objective.text.clear();
    assert!(form.params().is_err());
    form.objective.text = "Fix the bug".to_owned();
    let params = form.params().expect("a valid form");
    assert_eq!(params.objective.as_deref(), Some("Fix the bug"));
    assert_eq!(params.token_budget, Some(None), "an empty budget clears");
    assert_eq!(params.cost_budget_usd, None, "unchanged: absent keeps");
    assert_eq!(params.handover, None, "unchanged: absent keeps");
    // A changed handover is sent; a cleared one is an explicit null.
    form.handover.text = "notes".to_owned();
    let params = form.params().expect("a valid form");
    assert_eq!(params.handover, Some(Some("notes".to_owned())));
    form.handover.text.clear();
    form.handover_text = "notes".to_owned();
    let params = form.params().expect("a valid form");
    assert_eq!(params.handover, Some(None), "cleared: explicit null");
}

/// Where `text` is drawn on the last screen: its `(column, row)`.
fn find(screen: &str, text: &str) -> (u16, u16) {
    screen
        .lines()
        .enumerate()
        .find_map(|(row, line)| {
            let byte = line.find(text)?;
            Some((line[..byte].chars().count() as u16, row as u16))
        })
        .unwrap_or_else(|| panic!("{text:?} not on screen\n{screen}"))
}

#[test]
fn a_click_highlights_a_row_and_a_second_click_opens_its_detail() {
    let mut app = list_app();
    let drawn = rows(&render(100, 30, |frame| ui::draw(&mut app, frame))).join("\n");
    let (column, row) = find(&drawn, "2/3 Write the docs");
    click(&mut app, column, row);
    assert_eq!(selected(&app), 1, "the click highlights the row");
    assert!(matches!(app.goal.panel, Some(Panel::GoalList)));
    click(&mut app, column, row);
    assert!(
        matches!(&app.goal.panel, Some(Panel::QueuedDetail { goal_id }) if goal_id == "q-1"),
        "a click on the highlight opens the row's detail"
    );
}

#[test]
fn tab_cycles_the_queue_edit_fields_and_skips_a_disabled_cost() {
    let mut form = QueueEditForm::new(&upcoming("q-1", "Fix the bug"), true);
    assert_eq!(form.focus, Focus::Objective);
    form.switch_field(false);
    assert_eq!(form.focus, Focus::Tokens);
    form.switch_field(false);
    assert_eq!(form.focus, Focus::Cost);
    form.switch_field(false);
    assert_eq!(form.focus, Focus::Handover);
    form.switch_field(false);
    assert_eq!(form.focus, Focus::FreshContext);
    form.switch_field(false);
    assert_eq!(form.focus, Focus::Objective, "Tab wraps");
    form.switch_field(true);
    assert_eq!(form.focus, Focus::FreshContext, "Shift+Tab wraps back");
    // Without configured prices and no budget, the cost field is skipped.
    let mut form = QueueEditForm::new(&upcoming("q-1", "Fix the bug"), false);
    form.switch_field(false);
    form.switch_field(false);
    assert_eq!(
        form.focus,
        Focus::Handover,
        "the disabled cost field is skipped"
    );
}

#[test]
fn the_fresh_context_toggle_sends_only_a_change() {
    let mut form = QueueEditForm::new(&upcoming("q-1", "Fix the bug"), true);
    assert!(!form.fresh_context);
    assert_eq!(
        serde_json::to_value(form.params().unwrap()).unwrap()["freshContext"],
        serde_json::Value::Null,
        "an untouched toggle is absent (Null here: the key is skipped)"
    );

    form.switch_field(false);
    form.switch_field(false);
    form.switch_field(false);
    form.switch_field(false);
    assert_eq!(form.focus, Focus::FreshContext);
    form.apply(vibe_rs::chat_input::Action::Insert(' '));
    assert!(form.fresh_context, "space toggles the field on");
    let sent = serde_json::to_value(form.params().unwrap()).unwrap();
    assert_eq!(sent["freshContext"], json!(true));

    form.apply(vibe_rs::chat_input::Action::CursorLeft);
    assert!(!form.fresh_context, "left sets it off");
    assert_eq!(
        serde_json::to_value(form.params().unwrap()).unwrap()["freshContext"],
        serde_json::Value::Null,
        "back to the initial value sends nothing"
    );
}

#[test]
fn detail_l_opens_the_list_and_esc_returns_to_the_detail() {
    let mut app = App::default();
    app.goal.goal = Some(goal("Ship it"));
    goal::command(&mut app, &crate::support::stub(), "");
    assert!(matches!(app.goal.panel, Some(Panel::Detail)));

    goal::handle_key(
        &mut app,
        &crate::support::stub(),
        crate::support::key(KeyCode::Char('l')),
    );
    assert!(matches!(app.goal.panel, Some(Panel::GoalList)));

    goal::handle_key(
        &mut app,
        &crate::support::stub(),
        crate::support::key(KeyCode::Esc),
    );
    assert!(
        matches!(app.goal.panel, Some(Panel::Detail)),
        "Esc returns to the detail the list opened from"
    );
}

#[tokio::test]
async fn attach_fetches_the_queue_even_when_the_cache_is_empty() {
    let mut wired = Wired::ready();
    assert!(wired.app.goal.queue.is_empty(), "the cache starts empty");
    let goal = goal("Ship it");
    vibe_rs::goal::refresh::adopt_attached(&mut wired.app, &wired.client, Some(Box::new(goal)));
    let sent =
        tokio::time::timeout(std::time::Duration::from_millis(50), wired.frames.recv()).await;
    let frame = sent
        .expect("the attach re-pulls the queue even with an empty cache")
        .expect("a frame arrives");
    assert_eq!(frame["method"], json!("goal/queue/list"));
}
