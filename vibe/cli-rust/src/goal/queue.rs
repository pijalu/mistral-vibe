//! Queue command handlers: `/goal:next[:front|:last] <objective>`.

use std::sync::Arc;

use super::request;
use crate::app::{App, Severity};
use crate::server::Client;

/// Run `/goal:next:front <objective>`: queue a goal at the front of the queue.
pub fn queue_next_front(app: &mut App, client: &Arc<Client>, args: &str) {
    queue_next_at(app, client, args, true);
}

/// Run `/goal:next:last <objective>`: queue a goal at the back of the queue.
/// Also handles bare `/goal:next` (default placement is back).
pub fn queue_next_last(app: &mut App, client: &Arc<Client>, args: &str) {
    queue_next_at(app, client, args, false);
}

fn queue_next_at(app: &mut App, client: &Arc<Client>, args: &str, prepend: bool) {
    let objective = args.trim();
    if objective.is_empty() {
        crate::ui::notice::show_sticky(
            app,
            Severity::Information,
            "Usage: /goal:next[:front|:last] <objective> (default: last)",
        );
        return;
    }
    request::queue_append(app, client, objective.to_owned(), prepend);
}
