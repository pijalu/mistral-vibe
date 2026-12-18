//! `goal/set`, `goal/clear` and `goal/verify`; the goal itself comes back through `session/updated`.

use std::sync::Arc;

use super::event::{Event, BAD_RESPONSE};
use super::Panel;
use crate::app::{App, Severity};
use crate::server::{
    method, Client, GoalClearParams, GoalSetParams, GoalVerifyParams, GoalVerifyResponse,
};

mod queue;

pub use super::event::{apply_event, failure_notice};
pub(super) use queue::{queue_append, queue_clear, queue_remove, queue_reorder, queue_update};
// The push-refresh paths outside the goal module re-pull the queue through this.
pub(crate) use queue::queue_list;

/// A new goal; `replacing` names the goal it replaces.
pub(super) fn objective_params(replacing: Option<String>, objective: &str) -> GoalSetParams {
    GoalSetParams {
        replace: replacing.is_some(),
        expected_goal_id: replacing,
        objective: Some(objective.to_owned()),
        ..Default::default()
    }
}

/// Send `goal/set` for the current session.
pub(super) fn set(app: &mut App, client: &Arc<Client>, params: GoalSetParams) {
    send_set(app, client, params, None);
}

/// Send `goal/set`; `panel` reopens if the server rejects it.
pub(super) fn send_set(
    app: &mut App,
    client: &Arc<Client>,
    mut params: GoalSetParams,
    panel: Option<Panel>,
) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    params.session_id = session_id;
    send(
        app,
        client,
        method::GOAL_SET,
        serde_json::to_value(params),
        panel,
    );
}

/// Send `goal/clear` for `goal_id`.
pub(super) fn clear(app: &mut App, client: &Arc<Client>, goal_id: String) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let params = GoalClearParams {
        session_id,
        expected_goal_id: goal_id,
    };
    let params = serde_json::to_value(params);
    send(app, client, method::GOAL_CLEAR, params, None);
}

fn send(
    app: &App,
    client: &Arc<Client>,
    method: &'static str,
    params: serde_json::Result<serde_json::Value>,
    panel: Option<Panel>,
) {
    let Ok(params) = params else {
        return;
    };
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method, params).await {
            Ok(_) => Event::Done,
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, panel)
            }
        }
    });
}

/// Send `goal/verify` to run the current goal's verify command on demand.
/// Shows a "Running verification..." notice until the response arrives.
pub(super) fn queue_verify(app: &mut App, client: &Arc<Client>, goal_id: String) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let command = app
        .goal
        .goal
        .as_ref()
        .and_then(|g| g.verify_command.clone())
        .unwrap_or_default();
    let params = GoalVerifyParams {
        session_id,
        expected_goal_id: goal_id,
    };
    let Ok(params) = serde_json::to_value(params) else {
        return;
    };
    let running = match command.is_empty() {
        true => "Running verification...".to_owned(),
        false => format!("Running verification: `{command}`..."),
    };
    crate::ui::notice::show_sticky(app, Severity::Information, &running);
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method::GOAL_VERIFY, params).await {
            Ok(value) => match serde_json::from_value::<GoalVerifyResponse>(value) {
                Ok(response) => Event::VerifyResult(response.verified, response.message),
                Err(_) => Event::Failed(Severity::Warning, BAD_RESPONSE.to_owned(), None),
            },
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, None)
            }
        }
    });
}

/// Send `goal/set` with `pause_after_complete` armed or disarmed.
pub(super) fn set_pause_after_complete(
    app: &mut App,
    client: &Arc<Client>,
    goal_id: String,
    armed: bool,
) {
    let params = GoalSetParams {
        expected_goal_id: Some(goal_id),
        pause_after_complete: Some(armed),
        ..Default::default()
    };
    send_set(app, client, params, None);
}

/// Send `goal/set` with `verify_disabled` set.
pub(super) fn set_verify_disabled(
    app: &mut App,
    client: &Arc<Client>,
    goal_id: String,
    disabled: bool,
) {
    let params = GoalSetParams {
        expected_goal_id: Some(goal_id),
        verify_disabled: Some(disabled),
        ..Default::default()
    };
    send_set(app, client, params, None);
}
