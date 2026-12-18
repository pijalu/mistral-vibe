//! Wire types for goal queue RPCs: `UpcomingGoal` and `goal/queue/*`.

use serde::{Deserialize, Serialize};

/// `UpcomingGoal`: a queued goal waiting to become active.
#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpcomingGoal {
    pub id: String,
    #[serde(default)]
    pub name: Option<String>,
    pub objective: String,
    #[serde(default)]
    pub completion_criterion: Option<String>,
    #[serde(default)]
    pub verify_command: Option<String>,
    #[serde(default)]
    pub verify_timeout_ms: Option<u64>,
    #[serde(default)]
    pub fresh_context: bool,
    #[serde(default)]
    pub handover: Option<String>,
    #[serde(default)]
    pub token_budget: Option<u64>,
    #[serde(default)]
    pub cost_budget_usd: Option<f64>,
    #[serde(default)]
    pub created_at_ms: u64,
    #[serde(default)]
    pub updated_at_ms: u64,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueListParams {
    pub session_id: String,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueListResponse {
    #[serde(default)]
    pub goals: Vec<UpcomingGoal>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueAppendParams {
    pub session_id: String,
    pub objective: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub completion_criterion: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verify_command: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verify_timeout_ms: Option<u64>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub fresh_context: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub handover: Option<String>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub prepend: bool,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueAppendResponse {
    #[serde(default)]
    pub goals: Vec<UpcomingGoal>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueRemoveParams {
    pub session_id: String,
    pub goal_id: String,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueRemoveResponse {
    #[serde(default)]
    pub goals: Vec<UpcomingGoal>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueReorderParams {
    pub session_id: String,
    pub goal_id: String,
    pub direction: &'static str,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueReorderResponse {
    #[serde(default)]
    pub goals: Vec<UpcomingGoal>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueClearParams {
    pub session_id: String,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueClearResponse {
    #[serde(default)]
    pub cleared: Vec<UpcomingGoal>,
}

/// `goal/queue/update`: a sent field applies, an explicit null clears, an absent field keeps.
#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueUpdateParams {
    pub session_id: String,
    pub goal_id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub objective: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub token_budget: Option<Option<u64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cost_budget_usd: Option<Option<f64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub handover: Option<Option<String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fresh_context: Option<bool>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalQueueUpdateResponse {
    #[serde(default)]
    pub goals: Vec<UpcomingGoal>,
}
