//! The agents the app can run. Three are built in, the agents of this repository's `agents/` folder, run through their
//! `qa` command line: the site learner (`qa learn`), the functional tester (`qa test`) and the Playwright tests
//! (`qa export-tests`, `qa repair-tests`). Any other agent describes
//! itself in an `agent.json` in a folder under `<data folder>/agents`, so adding one means adding a folder, not
//! changing the app.

use crate::health;
use crate::models::{Check, Settings};
use crate::{Result, paths};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::path::Path;

pub const LEARNER: &str = "learning";
pub const TESTER: &str = "functional";
pub const PLAYWRIGHT: &str = "playwright";
pub const MANIFEST: &str = "agent.json";

/// One setting a run of the agent takes, shown as a field in the run dialog.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct AgentOption {
    pub name: String,
    pub label: String,
    /// int, bool or text
    pub kind: String,
    #[serde(default)]
    pub default: Value,
    #[serde(default)]
    pub help: String,
    /// For a bool: allowed only when the project allows it, like submitting forms
    #[serde(default)]
    pub needs_consent: bool,
}

/// The protocol versions an agent speaks (docs/AGENT_PROTOCOL_V2.md). An `agent.json` without it speaks version 1 only.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq)]
pub struct Protocol {
    pub min: u32,
    pub max: u32,
}

impl Default for Protocol {
    fn default() -> Self {
        Protocol { min: 1, max: 1 }
    }
}

/// The newest version ntests speaks, and the oldest it still runs.
pub const PROTOCOL: Protocol = Protocol { min: 1, max: 2 };

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Agent {
    pub id: String,
    pub name: String,
    /// What it does, in a sentence
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub version: String,
    /// The command line, run in the agent's folder. `{python}`, `{url}` and `{workspace}` are filled in.
    pub command: Vec<String>,
    #[serde(default)]
    pub options: Vec<AgentOption>,
    /// What it needs to run: python, llm, browser
    #[serde(default)]
    pub needs: Vec<String>,
    #[serde(default)]
    pub protocol: Protocol,
    #[serde(skip_deserializing)]
    pub folder: String,
    #[serde(skip_deserializing)]
    pub builtin: bool,
    #[serde(skip_deserializing)]
    pub enabled: bool,
    #[serde(skip_deserializing)]
    pub checks: Vec<Check>,
    #[serde(skip_deserializing)]
    pub ready: bool,
}

fn option(name: &str, label: &str, kind: &str, default: Value, help: &str) -> AgentOption {
    AgentOption { name: name.into(), label: label.into(), kind: kind.into(), default, help: help.into(), needs_consent: false }
}

fn builtin(id: &str, name: &str, description: &str, command: &str, options: Vec<AgentOption>) -> Agent {
    Agent {
        id: id.into(),
        name: name.into(),
        description: description.into(),
        version: String::new(),
        // Shown on the Agents page; the runner builds the real command line (runner::builtin_command)
        command: ["{python}", "-m", "qa_agents.cli", command, "{project}", "--url", "{url}", "--json"].map(String::from).to_vec(),
        options,
        needs: ["python", "llm", "browser"].map(String::from).to_vec(),
        protocol: PROTOCOL,
        folder: String::new(),
        builtin: true,
        enabled: true,
        checks: vec![],
        ready: false,
    }
}

/// The learner's options are RunOptions' own fields (visits, actions, headless, allowForms); the dialog shows them itself.
fn learner() -> Agent {
    builtin(
        LEARNER,
        "Site learner",
        "Explores the site like a senior QA, learns its pages, flows, rules and dependencies, and finds what broke since the last visit.",
        "learn",
        vec![
            option("visits", "Visits", "int", json!(2), "Visits in a row; each one learns from the ones before"),
            option("actions", "Actions per visit", "int", json!(40), "Most actions in each visit"),
            option("headless", "Hide the browser", "bool", json!(false), ""),
            AgentOption { needs_consent: true, ..option("allowForms", "Submit forms", "bool", json!(false), "Only for a site you may test") },
        ],
    )
}

/// The tester's options arrive in RunOptions' values, like an added agent's.
fn tester() -> Agent {
    builtin(
        TESTER,
        "Functional tester",
        "Designs test cases from what the learner knows, runs them in a real browser, and re-runs each failure in a clean one to confirm the bug.",
        "test",
        vec![
            option("feature", "Feature", "text", json!(""), "Only this feature, in your words: \"sign in\", \"checkout\". Empty tests everything known"),
            option("learnFirst", "Learn first", "bool", json!(false), "Learn the site before testing it"),
            option("confirm", "Confirm bugs", "bool", json!(true), "Re-run each failure in a clean browser before calling it a bug"),
            option("headless", "Hide the browser", "bool", json!(true), ""),
            AgentOption { needs_consent: true, ..option("allowForms", "Submit forms", "bool", json!(false), "Only for a site you may test") },
        ],
    )
}

/// Writes the flows that worked as Playwright tests, or runs them and lets the learner repair those whose controls moved.
fn playwright() -> Agent {
    builtin(
        PLAYWRIGHT,
        "Playwright tests",
        "Writes the flows that worked as Playwright tests that run without a model, and repairs them: a test whose control moved is replayed by the learner, a changed result is reported as a likely bug.",
        "repair-tests",
        vec![
            option("repair", "Run and repair", "bool", json!(true), "Run the tests and repair those whose controls moved. Off only writes them"),
            option("actions", "Actions for the repair visit", "int", json!(40), "Most actions while the learner replays the broken flows"),
            option("headless", "Hide the browser", "bool", json!(true), ""),
            AgentOption { needs_consent: true, ..option("allowForms", "Submit forms", "bool", json!(false), "Only for a site you may test") },
        ],
    )
}

pub fn is_builtin(id: &str) -> bool {
    id == LEARNER || id == TESTER || id == PLAYWRIGHT
}

fn read_manifest(folder: &Path) -> std::result::Result<Agent, String> {
    let text = std::fs::read_to_string(folder.join(MANIFEST)).map_err(|e| e.to_string())?;
    let agent: Agent = serde_json::from_str(&text).map_err(|e| e.to_string())?;
    let id_ok = !agent.id.is_empty() && agent.id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    if !id_ok {
        return Err("id must be letters, digits, - or _".into());
    }
    if agent.name.trim().is_empty() || agent.command.is_empty() {
        return Err("name and command are required".into());
    }
    Ok(agent)
}

/// An agent folder whose description can't be read still shows, with why, so it doesn't vanish silently.
fn broken(folder: &Path, problem: String) -> Agent {
    let name = folder.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
    Agent {
        id: name.clone(),
        name,
        description: String::new(),
        version: String::new(),
        command: vec![],
        options: vec![],
        needs: vec![],
        protocol: Protocol::default(),
        folder: folder.display().to_string(),
        builtin: false,
        enabled: false,
        checks: vec![Check { name: "Description".into(), ok: false, detail: format!("{MANIFEST}: {problem}"), fix: format!("Fix {MANIFEST} in this folder.") }],
        ready: false,
    }
}

fn check(agent: &mut Agent, settings: &Settings, model_ok: Option<bool>) {
    let folder = Path::new(&agent.folder);
    let mut checks = vec![Check {
        name: "Folder".into(),
        ok: folder.is_dir(),
        detail: agent.folder.clone(),
        fix: if agent.builtin { "Set the agents folder (the repository's agents/) in Settings.".into() } else { "The folder is gone. Add it again.".into() },
    }];
    if agent.builtin && folder.is_dir() && !folder.join(health::AGENT_SCRIPT).is_file() {
        checks[0] = Check { ok: false, detail: format!("No {} in {}", health::AGENT_SCRIPT, agent.folder), ..checks[0].clone() };
    }
    if agent.command.iter().any(|a| a == "{python}") {
        let python = health::python_for(settings);
        let ok = health::quiet_command(&python).arg("--version").output().is_ok_and(|o| o.status.success());
        checks.push(Check { name: "Python".into(), ok, detail: python.display().to_string(), fix: if ok { String::new() } else { "Set the agents' Python in Settings.".into() } });
    }
    if let (true, Some(ok)) = (agent.needs.iter().any(|n| n == "llm"), model_ok) {
        // A run starts a local model itself, so a model that's down is shown, not counted against being ready
        checks.push(Check { name: "Model".into(), ok, detail: settings.llm_url.clone(), fix: if ok { String::new() } else { "Start the model, or let a run start it.".into() } });
    }
    for c in &mut checks {
        if c.ok {
            c.fix.clear();
        }
    }
    agent.ready = checks.iter().filter(|c| c.name != "Model").all(|c| c.ok);
    agent.checks = checks;
}

/// Every agent: the built-in ones first, then the added ones by name. `look_at_model` asks the model once, which
/// takes up to 3 seconds when it's down.
pub fn list(settings: &Settings, look_at_model: bool) -> Result<Vec<Agent>> {
    let folder = health::agent_dir(settings).display().to_string();
    let mut agents: Vec<Agent> = [learner(), tester(), playwright()].into_iter().map(|a| Agent { folder: folder.clone(), ..a }).collect();

    let mut added = vec![];
    if let Ok(entries) = std::fs::read_dir(paths::agents_dir()) {
        for folder in entries.flatten().map(|e| e.path()).filter(|p| p.is_dir()) {
            added.push(match read_manifest(&folder) {
                Ok(agent) if is_builtin(&agent.id) => broken(&folder, format!("id \"{}\" is a built-in agent's", agent.id)),
                Ok(agent) if agent.protocol.min > PROTOCOL.max || agent.protocol.max < PROTOCOL.min || agent.protocol.min > agent.protocol.max => broken(
                    &folder,
                    format!("speaks protocol {} to {}, and ntests {} to {}", agent.protocol.min, agent.protocol.max, PROTOCOL.min, PROTOCOL.max),
                ),
                Ok(agent) => Agent { folder: folder.display().to_string(), ..agent },
                Err(problem) => broken(&folder, problem),
            });
        }
    }
    added.sort_by_key(|a| a.name.to_lowercase());
    agents.extend(added);

    let model_ok = (look_at_model && agents.iter().any(|a| a.needs.iter().any(|n| n == "llm"))).then(|| health::model_answers(&settings.llm_url));
    for agent in &mut agents {
        if agent.command.is_empty() {
            continue; // a broken description, already says why
        }
        agent.enabled = !settings.disabled_agents.contains(&agent.id);
        check(agent, settings, model_ok);
    }
    Ok(agents)
}

pub fn is_enabled(settings: &Settings, id: &str) -> bool {
    !settings.disabled_agents.iter().any(|d| d == id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn agents_are_the_built_in_learner_and_the_folders_added() {
        let home = tempfile::tempdir().unwrap();
        // SAFETY: tests in this module are the only ones reading NTESTS_HOME
        unsafe { std::env::set_var("NTESTS_HOME", home.path()) };
        let add = |folder: &str, text: &str| {
            let dir = paths::agents_dir().join(folder);
            std::fs::create_dir_all(&dir).unwrap();
            std::fs::write(dir.join(MANIFEST), text).unwrap();
        };
        add("a11y", r#"{"id":"a11y","name":"Accessibility","command":["node","check.js","{url}"],"needs":["browser"]}"#);
        add("bad", "{ not json");
        add("copy", r#"{"id":"learning","name":"Mine","command":["x"]}"#);

        let settings = Settings { agent_dir: "Z:/nowhere".into(), disabled_agents: vec!["a11y".into()], ..Settings::default() };
        let agents = list(&settings, false).unwrap();
        let ids: Vec<&str> = agents.iter().map(|a| a.id.as_str()).collect();
        assert_eq!(ids, ["learning", "functional", "playwright", "a11y", "bad", "copy"]);

        assert!(agents[0].builtin && agents[0].enabled && agents[1].builtin);
        assert_eq!((agents[0].options.len(), agents[1].options.len()), (4, 5));
        assert!(agents[0].folder.ends_with("agents"), "a checkout finds its own agents folder: {}", agents[0].folder);
        assert!(!agents[3].enabled && agents[3].ready, "an agent that's off still says whether it could run");
        assert!(agents[4].checks[0].detail.starts_with(MANIFEST));
        assert!(agents[5].checks[0].detail.contains("built-in"));
        assert!(!is_enabled(&settings, "a11y") && is_enabled(&settings, LEARNER));
    }
}
