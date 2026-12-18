//! The `goal/queue/*` requests; every response replaces the cached queue.

use std::sync::Arc;

use super::super::event::{failure_notice, Event, BAD_RESPONSE};
use super::super::Panel;
use crate::app::{App, Severity};
use crate::server::{
    method, Client, GoalQueueAppendParams, GoalQueueAppendResponse, GoalQueueClearParams,
    GoalQueueClearResponse, GoalQueueListParams, GoalQueueListResponse, GoalQueueRemoveParams,
    GoalQueueRemoveResponse, GoalQueueReorderParams, GoalQueueReorderResponse,
    GoalQueueUpdateParams, GoalQueueUpdateResponse,
};

/// Send `goal/queue/list`; the response replaces the cached queue.
/// `silent` drops failures: background refreshes stay quiet on old servers (ADR 0014).
pub(crate) fn queue_list(app: &mut App, client: &Arc<Client>, silent: bool) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    // Without a runtime (unit tests driving keys directly), skip the fetch:
    // the pane still opens from the cached queue.
    if tokio::runtime::Handle::try_current().is_err() {
        return;
    }
    let params = GoalQueueListParams { session_id };
    let Ok(params) = serde_json::to_value(params) else {
        return;
    };
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method::GOAL_QUEUE_LIST, params).await {
            Ok(value) => match serde_json::from_value::<GoalQueueListResponse>(value) {
                Ok(response) => Event::QueueList(response.goals),
                Err(_) if silent => Event::Done,
                Err(_) => Event::Failed(Severity::Warning, BAD_RESPONSE.to_owned(), None),
            },
            Err(_) if silent => Event::Done,
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, None)
            }
        }
    });
}

/// Send `goal/queue/append` to queue a new goal; `prepend` puts it at the front.
pub(crate) fn queue_append(app: &mut App, client: &Arc<Client>, objective: String, prepend: bool) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let params = GoalQueueAppendParams {
        session_id,
        objective,
        name: None,
        completion_criterion: None,
        verify_command: None,
        verify_timeout_ms: None,
        fresh_context: false,
        handover: None,
        prepend,
    };
    let Ok(params) = serde_json::to_value(params) else {
        return;
    };
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method::GOAL_QUEUE_APPEND, params).await {
            Ok(value) => match serde_json::from_value::<GoalQueueAppendResponse>(value) {
                Ok(response) => Event::QueueList(response.goals),
                Err(_) => Event::Failed(Severity::Warning, BAD_RESPONSE.to_owned(), None),
            },
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, None)
            }
        }
    });
}

/// Send `goal/queue/clear` to remove all queued goals.
pub(crate) fn queue_clear(app: &mut App, client: &Arc<Client>) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let params = GoalQueueClearParams { session_id };
    let Ok(params) = serde_json::to_value(params) else {
        return;
    };
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method::GOAL_QUEUE_CLEAR, params).await {
            Ok(value) => match serde_json::from_value::<GoalQueueClearResponse>(value) {
                // `cleared` lists the removed goals; the queue itself is now empty.
                Ok(_) => Event::QueueCleared,
                Err(_) => Event::Failed(Severity::Warning, BAD_RESPONSE.to_owned(), None),
            },
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, None)
            }
        }
    });
}

/// Send `goal/queue/remove` to remove a queued goal by ID.
pub(crate) fn queue_remove(app: &mut App, client: &Arc<Client>, goal_id: String) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let params = GoalQueueRemoveParams {
        session_id,
        goal_id,
    };
    let Ok(params) = serde_json::to_value(params) else {
        return;
    };
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method::GOAL_QUEUE_REMOVE, params).await {
            Ok(value) => match serde_json::from_value::<GoalQueueRemoveResponse>(value) {
                Ok(response) => Event::QueueList(response.goals),
                Err(_) => Event::Failed(Severity::Warning, BAD_RESPONSE.to_owned(), None),
            },
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, None)
            }
        }
    });
}

/// Send `goal/queue/reorder` to move a queued goal up or down.
pub(crate) fn queue_reorder(
    app: &mut App,
    client: &Arc<Client>,
    goal_id: String,
    direction: &'static str,
) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let params = GoalQueueReorderParams {
        session_id,
        goal_id,
        direction,
    };
    let Ok(params) = serde_json::to_value(params) else {
        return;
    };
    let down = direction == "down";
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method::GOAL_QUEUE_REORDER, params).await {
            Ok(value) => match serde_json::from_value::<GoalQueueReorderResponse>(value) {
                Ok(response) => Event::QueueReordered(response.goals, down),
                Err(_) => Event::Failed(Severity::Warning, BAD_RESPONSE.to_owned(), None),
            },
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, None)
            }
        }
    });
}

/// Send `goal/queue/update` to edit a queued goal; `panel` reopens if the server rejects it.
pub(crate) fn queue_update(
    app: &mut App,
    client: &Arc<Client>,
    mut params: GoalQueueUpdateParams,
    panel: Option<Panel>,
) {
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    params.session_id = session_id;
    let Ok(params) = serde_json::to_value(params) else {
        return;
    };
    let client = client.clone();
    crate::ui_event::spawn(app, async move {
        match client.request_err(method::GOAL_QUEUE_UPDATE, params).await {
            Ok(value) => match serde_json::from_value::<GoalQueueUpdateResponse>(value) {
                Ok(response) => Event::QueueUpdated(response.goals),
                Err(_) => Event::Failed(Severity::Warning, BAD_RESPONSE.to_owned(), panel),
            },
            Err(error) => {
                let (severity, text) = failure_notice(&error);
                Event::Failed(severity, text, panel)
            }
        }
    });
}
