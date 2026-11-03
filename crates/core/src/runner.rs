//! Runs the Python agent for a project and follows it. The agent is started through its own command line, in its own
//! folder, so the Python project needs no change. Every line it prints is saved to the run's log first, then handed on
//! as an event, so a screen that reloads can rebuild the run from the log.

use crate::events::{self, Event};
use crate::health::{self, AGENT_SCRIPT, quiet_command};
use crate::agents::{self, Agent};
use crate::models::{Project, Run, RunOptions, Settings};
use crate::store::{Store, new_id, now};
use crate::{Error, Result, paths, secrets};
use serde::Serialize;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone, Serialize)]
#[serde(tag = "type", rename_all_fields = "camelCase")]
pub enum Update {
    Line { run_id: String, line: String, event: Option<Event> },
    Ended { run: Run },
    /// A plan's last step ended, or it stopped early
    PlanEnded { plan_id: String, group_id: String, ok: bool, summary: String },
}

pub type Listener = Arc<dyn Fn(Update) + Send + Sync>;

/// The site profile the agents read: fixed field values, and logins as names of environment variables.
fn write_profile(project: &Project) -> Result<Option<PathBuf>> {
    if project.field_values.is_empty() && project.logins.is_empty() {
        return Ok(None);
    }
    let credentials: serde_json::Map<String, serde_json::Value> =
        project.logins.iter().enumerate().map(|(n, keyword)| (keyword.clone(), secrets::env_name(n).into())).collect();
    let profile = serde_json::json!({
        "environment": if project.environment == "production" { "production" } else { "test" },
        "field_values": project.field_values,
        "credentials": credentials,
        "allowed_action_patterns": [],
    });
    std::fs::create_dir_all(paths::profiles_dir())?;
    let path = paths::profiles_dir().join(format!("{}.json", project.id));
    std::fs::write(&path, serde_json::to_string_pretty(&profile)?)?;
    Ok(Some(path))
}

pub fn pid_alive(pid: u32) -> bool {
    if cfg!(windows) {
        quiet_command("tasklist")
            .args(["/FI", &format!("PID eq {pid}"), "/NH", "/FO", "CSV"])
            .output()
            .map(|out| String::from_utf8_lossy(&out.stdout).contains(&format!("\"{pid}\"")))
            .unwrap_or(false)
    } else {
        quiet_command("kill").args(["-0", &pid.to_string()]).status().map(|s| s.success()).unwrap_or(false)
    }
}

/// Stops a process and everything it started, which includes the agent's browser.
pub fn kill_tree(pid: u32) {
    if cfg!(windows) {
        let _ = quiet_command("taskkill").args(["/T", "/F", "/PID", &pid.to_string()]).output();
    } else {
        let _ = quiet_command("pkill").args(["-TERM", "-P", &pid.to_string()]).output();
        let _ = quiet_command("kill").args(["-TERM", &pid.to_string()]).output();
    }
}

/// Runs this process follows. Their end is recorded by their own watcher, which knows the exit code.
static WATCHED: Mutex<Vec<String>> = Mutex::new(Vec::new());

fn watched(run_id: &str) -> bool {
    WATCHED.lock().map(|w| w.iter().any(|id| id == run_id)).unwrap_or(false)
}

/// Runs nobody follows any more, left as running by an app or CLI that closed or crashed: still alive, or interrupted.
pub fn recover(store: &Store) -> Result<()> {
    for run in store.running()? {
        if !watched(&run.id) && !run.pid.is_some_and(pid_alive) {
            store.finish_run(&run.id, "interrupted", None, "The app closed while it ran. What it learned so far is kept.")?;
        }
    }
    Ok(())
}

/// The agent a run is for: None for the site learner, which has its own command line.
fn agent_of(options: &RunOptions) -> &str {
    if options.agent.is_empty() { agents::LEARNER } else { &options.agent }
}

/// Whether a run can start, and the added agent it runs, if it isn't the site learner.
pub fn check_can_start(store: &Store, project: &Project, options: &RunOptions) -> Result<Option<Agent>> {
    let id = agent_of(options);
    let settings = store.settings()?;
    let agent = if id == agents::LEARNER {
        None
    } else {
        Some(agents::list(&settings, false)?.into_iter().find(|a| a.id == id).ok_or_else(|| Error::not_found(format!("No agent {id}. See the Agents page.")))?)
    };
    let name = agent.as_ref().map_or("The site learner", |a| a.name.as_str());
    if agent.is_none() && (options.visits == 0 || options.visits > 10 || options.actions == 0 || options.actions > 500) {
        return Err(Error::invalid("Visits must be 1 to 10, and actions per visit 1 to 500."));
    }
    let wants_forms = match &agent {
        None => options.allow_forms,
        Some(a) => a.options.iter().any(|o| o.needs_consent && options.values.get(&o.name).unwrap_or(&o.default) == &serde_json::Value::Bool(true)),
    };
    if wants_forms && !project.allow_forms {
        return Err(Error::invalid("This project doesn't allow submitting forms. Allow it in the project's settings first, only for a site you may test."));
    }
    if store.running()?.iter().any(|r| r.project_id == project.id && r.agent_id == id && r.pid.is_some_and(pid_alive)) {
        return Err(Error::conflict(format!("{name} is already running on this project. Two at once would share one memory of the site.")));
    }
    if !agents::is_enabled(&settings, id) {
        return Err(Error::not_ready(format!("{name} is turned off. Turn it on in Agents.")));
    }
    let checks = match &agent {
        None => health::check(&settings).checks,
        Some(a) => a.checks.clone(),
    };
    if let Some(problem) = checks.iter().find(|c| !c.ok && c.name != "Model") {
        return Err(Error::not_ready(format!("{name}: {}: {}. {}", problem.name, problem.detail, problem.fix)));
    }
    Ok(agent)
}

/// An added agent's command line from its agent.json, with its options as `--name value`, or `--name` for a bool
/// that is on.
fn agent_command(agent: &Agent, project: &Project, options: &RunOptions, python: &Path) -> Result<(Command, PathBuf)> {
    let workspace = paths::work_dir(&agent.id);
    std::fs::create_dir_all(&workspace)?;
    let fill = |part: &str| part.replace("{python}", &python.display().to_string()).replace("{url}", &project.url).replace("{workspace}", &workspace.display().to_string());
    let mut parts = agent.command.iter().map(|p| fill(p));
    let program = parts.next().unwrap_or_default();
    let mut command = quiet_command(&program);
    command.args(parts).current_dir(&agent.folder);
    for option in &agent.options {
        match options.values.get(&option.name).unwrap_or(&option.default) {
            serde_json::Value::Bool(true) => {
                command.arg(format!("--{}", option.name));
            }
            serde_json::Value::Bool(false) | serde_json::Value::Null => {}
            serde_json::Value::String(text) => {
                command.arg(format!("--{}", option.name)).arg(text);
            }
            other => {
                command.arg(format!("--{}", option.name)).arg(other.to_string());
            }
        }
    }
    Ok((command, PathBuf::from(program)))
}

fn learner_command(settings: &Settings, options: &RunOptions, python: &Path, profile: Option<&Path>) -> Command {
    let mut command = quiet_command(python);
    command
        .arg("-u")
        .arg(Path::new(&settings.agent_dir).join(AGENT_SCRIPT))
        .args(["--runs", &options.visits.to_string(), "--actions", &options.actions.to_string()])
        .arg("--workspace")
        .arg(paths::sites_dir())
        .current_dir(&settings.agent_dir);
    if options.allow_forms {
        command.arg("--allow-forms");
    }
    if options.headless {
        command.arg("--headless");
    }
    if options.vision {
        command.arg("--vision");
    }
    if let Some(profile) = profile {
        command.arg("--profile").arg(profile);
    }
    command
}

fn follow(source: impl Read + Send + 'static, run_id: String, log: Arc<Mutex<std::fs::File>>, seen: Arc<Mutex<Vec<Event>>>, listener: Listener) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        let mut reader = BufReader::new(source);
        let mut buffer = Vec::new();
        while reader.read_until(b'\n', &mut buffer).map(|n| n > 0).unwrap_or(false) {
            let line = String::from_utf8_lossy(&buffer).trim_end_matches(['\r', '\n']).to_string();
            buffer.clear();
            if let Ok(mut file) = log.lock() {
                let _ = writeln!(file, "{line}");
            }
            let event = events::parse(&line);
            if let (Some(e), Ok(mut all)) = (&event, seen.lock()) {
                all.push(e.clone());
            }
            listener(Update::Line { run_id: run_id.clone(), line, event });
        }
    })
}

/// Starts a run and returns at once. The listener hears every line, then the end.
pub fn start(store: &Store, db_path: &Path, project: &Project, options: &RunOptions, listener: Listener) -> Result<Run> {
    let agent = check_can_start(store, project, options)?;
    let settings = store.settings()?;
    let python = health::python_for(&settings);
    let profile = write_profile(project)?;
    let run_id = new_id("r");
    std::fs::create_dir_all(paths::runs_dir())?;
    std::fs::create_dir_all(paths::sites_dir())?;
    let log_path = paths::runs_dir().join(format!("{run_id}.log"));

    let (mut command, program) = match &agent {
        None => {
            let mut command = learner_command(&settings, options, &python, profile.as_deref());
            command.arg(&project.url);
            (command, python.clone())
        }
        Some(agent) => agent_command(agent, project, options, &python)?,
    };
    command
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("LOCAL_LLM_BASE_URL", &settings.llm_url)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(profile) = &profile {
        // Added agents find the site profile here; the learner also gets it as --profile
        command.env("NTESTS_PROFILE", profile);
    }
    for (n, keyword) in project.logins.iter().enumerate() {
        if let Some(value) = secrets::read(&project.id, keyword)? {
            command.env(secrets::env_name(n), value);
        }
    }

    let mut child = command.spawn().map_err(|e| Error::not_ready(format!("Could not start {}: {e}", program.display())))?;
    let pid = child.id();
    let learner = agent.is_none();
    let run = Run {
        id: run_id.clone(),
        project_id: project.id.clone(),
        agent_id: agent_of(options).into(),
        group_id: if options.group_id.is_empty() { run_id.clone() } else { options.group_id.clone() },
        plan_id: options.plan_id.clone(),
        status: "running".into(),
        visits: if learner { options.visits } else { 0 },
        actions: if learner { options.actions } else { 0 },
        headless: options.headless,
        allow_forms: options.allow_forms,
        vision: options.vision,
        started_at: now(),
        ended_at: None,
        exit_code: None,
        pid: Some(pid),
        log_path: log_path.display().to_string(),
        summary: String::new(),
    };
    store.insert_run(&run)?;
    if let Ok(mut w) = WATCHED.lock() {
        w.push(run_id.clone());
    }

    let log = Arc::new(Mutex::new(std::fs::File::create(&log_path)?));
    let seen = Arc::new(Mutex::new(Vec::new()));
    let out = follow(child.stdout.take().unwrap(), run_id.clone(), log.clone(), seen.clone(), listener.clone());
    let err = follow(child.stderr.take().unwrap(), run_id.clone(), log, seen.clone(), listener.clone());
    let db_path = db_path.to_path_buf();
    std::thread::spawn(move || {
        let code = child.wait().ok().and_then(|s| s.code());
        let _ = out.join();
        let _ = err.join();
        let summary = events::ending(&seen.lock().map(|e| e.clone()).unwrap_or_default(), code);
        let status = if code == Some(0) { "completed" } else { "failed" };
        if let Ok(store) = Store::open(&db_path) {
            let _ = store.finish_run(&run_id, status, code, &summary);
            if let Ok(mut w) = WATCHED.lock() {
                w.retain(|id| id != &run_id);
            }
            if let Ok(run) = store.run(&run_id) {
                notify_end(&store, &run);
                listener(Update::Ended { run });
            }
        }
    });
    Ok(run)
}

/// A notification for a run that ended by itself: what broke since the last visit first, as that is what to act on.
fn notify_end(store: &Store, run: &Run) {
    if run.status == "stopped" {
        return; // the user did it, so there's nothing to tell them
    }
    let Ok(project) = store.project(&run.project_id) else { return };
    // An added agent's run is named after it, so runs started together can be told apart
    let who = if run.agent_id == agents::LEARNER { project.name.clone() } else { format!("{} ({})", project.name, run.agent_id) };
    let regressions: Vec<String> = crate::findings::of_project(store, &project)
        .unwrap_or_default()
        .into_iter()
        .filter(|f| f.kind == "regression" && f.status == "open" && f.agent == run.agent_id)
        .map(|f| f.title)
        .collect();
    let (tone, title, body) = if run.status != "completed" {
        ("fail", format!("{who}: the run failed"), run.summary.clone())
    } else if !regressions.is_empty() {
        ("fail", format!("{who}: {} flow{} broke since an earlier visit", regressions.len(), if regressions.len() == 1 { "" } else { "s" }), regressions.join("\n"))
    } else {
        ("pass", format!("{who}: run finished"), run.summary.clone())
    };
    let _ = store.notify(tone, &title, &body, Some(&project.id), Some(&run.id));
}

pub fn stop(store: &Store, run_id: &str) -> Result<Run> {
    let run = store.run(run_id)?;
    if run.status != "running" {
        return Ok(run);
    }
    store.finish_run(run_id, "stopped", None, "Stopped by you. What it learned so far is kept.")?;
    if let Some(pid) = run.pid {
        kill_tree(pid);
    }
    store.run(run_id)
}

/// The run's printed lines, from its log.
pub fn log_lines(run: &Run) -> Vec<String> {
    std::fs::read(&run.log_path).map(|b| String::from_utf8_lossy(&b).lines().map(String::from).collect()).unwrap_or_default()
}

pub fn events_of(run: &Run) -> Vec<Event> {
    log_lines(run).iter().filter_map(|l| events::parse(l)).collect()
}
