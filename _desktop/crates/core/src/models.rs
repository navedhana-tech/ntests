//! What the app stores and sends to the screens. Field names are camelCase on the wire.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Project {
    pub id: String,
    pub name: String,
    pub url: String,
    /// local, staging or production
    pub environment: String,
    pub allow_forms: bool,
    /// Field keyword -> value typed into fields whose label, name or placeholder contains it
    pub field_values: BTreeMap<String, String>,
    /// Field keywords with a value kept in the OS keychain, like "password"
    pub logins: Vec<String>,
    pub notes: String,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct ProjectInput {
    pub name: String,
    pub url: String,
    pub environment: String,
    pub allow_forms: bool,
    #[serde(default)]
    pub field_values: BTreeMap<String, String>,
    #[serde(default)]
    pub notes: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct RunOptions {
    /// Visits in a row; each one learns from the ones before
    pub visits: u32,
    /// Most actions in each visit
    pub actions: u32,
    pub headless: bool,
    pub allow_forms: bool,
    /// Send screenshots to the model for pages with little text
    pub vision: bool,
    /// The agent to run; empty is the site learner, which the fields above are for
    #[serde(default)]
    pub agent: String,
    /// Another agent's run options, by name, from its agent.json
    #[serde(default)]
    pub values: BTreeMap<String, serde_json::Value>,
    /// Runs started together share it, so the run page can show them side by side. Empty starts a new group.
    #[serde(default)]
    pub group_id: String,
    /// The plan that started it, if any
    #[serde(default)]
    pub plan_id: String,
}

fn learner_id() -> String {
    crate::agents::LEARNER.into()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Run {
    pub id: String,
    pub project_id: String,
    #[serde(default = "learner_id")]
    pub agent_id: String,
    /// The id of the first run started with it, or its own
    #[serde(default)]
    pub group_id: String,
    /// The plan that started it, or empty
    #[serde(default)]
    pub plan_id: String,
    /// running, completed, failed, stopped or interrupted
    pub status: String,
    pub visits: u32,
    pub actions: u32,
    pub headless: bool,
    pub allow_forms: bool,
    pub vision: bool,
    pub started_at: String,
    pub ended_at: Option<String>,
    pub exit_code: Option<i32>,
    pub pid: Option<u32>,
    pub log_path: String,
    /// Why it ended, in a sentence
    pub summary: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Settings {
    /// The Python that runs the agents; empty means found next to the agent folder
    pub python: String,
    /// The folder holding run_learning_agent.py
    pub agent_dir: String,
    pub llm_url: String,
    pub default_visits: u32,
    pub default_actions: u32,
    pub default_headless: bool,
    /// light, dark or system
    pub theme: String,
    /// Agents turned off on the Agents page
    #[serde(default)]
    pub disabled_agents: Vec<String>,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            python: String::new(),
            agent_dir: std::env::var("NTESTS_AGENT_DIR").unwrap_or_default(),
            llm_url: std::env::var("LOCAL_LLM_BASE_URL").unwrap_or_else(|_| "http://127.0.0.1:8080/v1".into()),
            default_visits: 2,
            default_actions: 40,
            default_headless: false,
            theme: "system".into(),
            disabled_agents: vec![],
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Check {
    pub name: String,
    pub ok: bool,
    pub detail: String,
    /// What to do about it, when not ok
    pub fix: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Health {
    pub checks: Vec<Check>,
    pub ready: bool,
    pub python: String,
    pub data_dir: String,
}
