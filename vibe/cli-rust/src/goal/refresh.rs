//! Keep the cached goal queue fresh when a server push may have changed it.

use std::sync::Arc;

use super::{request, Panel};
use crate::app::App;
use crate::server::{Client, PublicGoal};

/// Whether a push can leave a stale cache: the queue holds goals or a panel shows it.
pub fn cached(app: &App) -> bool {
    !app.goal.queue.is_empty()
        || matches!(
            app.goal.panel,
            Some(Panel::GoalList | Panel::QueuedDetail { .. } | Panel::QueueEdit { .. })
        )
}

/// Re-pull the queue after a goal notice, when a cache exists to keep fresh.
/// Silent: a server without queue support must not raise a notice (ADR 0014).
pub fn on_notice(app: &mut App, client: &Arc<Client>) {
    if cached(app) {
        request::queue_list(app, client, true);
    }
}

/// Adopt an attached session's goal, re-pulling the queue it left behind: after a
/// restart the cache starts empty, so the fetch gates on the goal, not the cache.
pub fn adopt_attached(app: &mut App, client: &Arc<Client>, goal: Option<Box<PublicGoal>>) {
    let has_goal = goal.is_some();
    super::tracking::adopt(app, goal, true);
    if has_goal {
        request::queue_list(app, client, true);
    }
}
