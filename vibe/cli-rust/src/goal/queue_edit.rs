//! The queued-goal edit form of `/goal list`: objective, budgets and handover,
//! saved through `goal/queue/update` (a sent field applies, null clears, absent keeps).

use crossterm::event::KeyEvent;

use super::format;
use crate::chat_input::Action;
use crate::proxy_setup::Field;
use crate::server::{GoalQueueUpdateParams, UpcomingGoal};

const EMPTY_OBJECTIVE: &str = "Enter an objective.";

/// The field Tab moves between.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Focus {
    #[default]
    Objective,
    Tokens,
    Cost,
    Handover,
    FreshContext,
}

pub struct QueueEditForm {
    pub goal_id: String,
    pub objective: Field,
    pub budget: Field,
    pub cost_budget: Field,
    pub handover: Field,
    /// The goal's cost budget and handover, so only a change is sent.
    pub cost_budget_usd: Option<f64>,
    pub handover_text: String,
    /// The fresh-context toggle and its initial value, so only a change is sent.
    pub fresh_context: bool,
    pub fresh_context_initial: bool,
    /// The session's model has no configured prices and the goal has no cost
    /// budget to remove: Tab skips the cost budget field, which says why.
    pub cost_budget_disabled: bool,
    pub focus: Focus,
    pub error: Option<&'static str>,
}

impl QueueEditForm {
    /// `cost_budget_available`: the session's model has configured prices.
    pub fn new(goal: &UpcomingGoal, cost_budget_available: bool) -> Self {
        let mut objective = Field::new(goal.objective.clone());
        // Typing appends to the objective; the budget fields select all on Tab-in.
        objective.anchor = None;
        Self {
            goal_id: goal.id.clone(),
            objective,
            budget: Field::new(format::budget_text(goal.token_budget)),
            cost_budget: Field::new(format::cost_budget_text(goal.cost_budget_usd)),
            handover: Field::new(goal.handover.clone().unwrap_or_default()),
            cost_budget_usd: goal.cost_budget_usd,
            handover_text: goal.handover.clone().unwrap_or_default(),
            fresh_context: goal.fresh_context,
            fresh_context_initial: goal.fresh_context,
            cost_budget_disabled: !cost_budget_available && goal.cost_budget_usd.is_none(),
            focus: Focus::Objective,
            error: None,
        }
    }

    /// Edit the focused field with `key`; Tab, Enter and Esc are the caller's.
    pub fn edit(&mut self, key: &KeyEvent) {
        if let Some(action) = crate::keymap::action_for(key) {
            self.apply(action);
        }
    }

    pub fn apply(&mut self, action: Action) {
        self.error = None;
        if self.focus == Focus::FreshContext {
            match action {
                Action::Insert(' ') => self.fresh_context = !self.fresh_context,
                Action::CursorLeft => self.fresh_context = false,
                Action::CursorRight => self.fresh_context = true,
                _ => {}
            }
            return;
        }
        let field = match self.focus {
            Focus::Objective => Some(&mut self.objective),
            Focus::Tokens => Some(&mut self.budget),
            Focus::Cost => Some(&mut self.cost_budget),
            Focus::Handover => Some(&mut self.handover),
            Focus::FreshContext => None,
        };
        // Every field is single-line: a newline never inserts.
        if let Some(field) = field {
            if action != Action::Insert('\n') {
                field.edit(action);
            }
        }
    }

    /// Tab moves to the next field, Shift+Tab (`back`) to the previous one, wrapping
    /// past a disabled cost budget field.
    pub fn switch_field(&mut self, back: bool) {
        let next = |focus| match (focus, back) {
            (Focus::Objective, false) => Focus::Tokens,
            (Focus::Tokens, false) => Focus::Cost,
            (Focus::Cost, false) => Focus::Handover,
            (Focus::Handover, false) => Focus::FreshContext,
            (Focus::FreshContext, false) => Focus::Objective,
            (Focus::Objective, true) => Focus::FreshContext,
            (Focus::FreshContext, true) => Focus::Handover,
            (Focus::Handover, true) => Focus::Cost,
            (Focus::Cost, true) => Focus::Tokens,
            (Focus::Tokens, true) => Focus::Objective,
        };
        self.focus = next(self.focus);
        if self.focus == Focus::Cost && self.cost_budget_disabled {
            self.focus = next(self.focus);
        }
        let field = match self.focus {
            Focus::Objective | Focus::FreshContext => None,
            Focus::Tokens => Some(&mut self.budget),
            Focus::Cost => Some(&mut self.cost_budget),
            Focus::Handover => Some(&mut self.handover),
        };
        if let Some(field) = field {
            field.edit(Action::SelectAll);
        }
    }

    /// The `goal/queue/update` edit, or why the form cannot be saved.
    pub fn params(&self) -> Result<GoalQueueUpdateParams, &'static str> {
        let objective = self.objective.text.trim();
        if objective.is_empty() {
            return Err(EMPTY_OBJECTIVE);
        }
        let budget = format::parse_budget(&self.budget.text)?;
        let cost_budget = format::parse_cost_budget(&self.cost_budget.text)?;
        // Compared as shown, so an untouched field never sends the value back.
        let shown = format::cost_budget_text;
        let cost_changed = shown(cost_budget) != shown(self.cost_budget_usd);
        let handover = self.handover.text.trim();
        let handover_changed = handover != self.handover_text;
        Ok(GoalQueueUpdateParams {
            session_id: String::new(),
            goal_id: self.goal_id.clone(),
            objective: Some(objective.to_owned()),
            name: None,
            token_budget: Some(budget),
            cost_budget_usd: cost_changed.then_some(cost_budget),
            handover: handover_changed.then(|| {
                if handover.is_empty() {
                    None
                } else {
                    Some(handover.to_owned())
                }
            }),
            fresh_context: (self.fresh_context != self.fresh_context_initial)
                .then_some(self.fresh_context),
        })
    }
}
