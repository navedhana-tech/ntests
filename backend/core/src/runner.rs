//! Runs an agent for a project and follows it. The built-in agents are started through the agents' `qa` command line
//! (`python -m qa_agents.cli learn|test <project> --url ... --json`), added agents through their `agent.json`. Every
//! line an agent prints is saved to the run's log first, then handed on as an event, so a screen that reloads can
//! rebuild the run from the log. The contract is in docs/ARCHITECTURE.md.

use crate::events::{self, Event};
use crate::health::{self, quiet_command};
use crate::agents::{self, Agent};
use crate::models::{Project, Run, RunOptions, Settings};
use crate::store::{Store, new_id, now};
use crate::{Error, Result, paths, secrets};
use serde::Serialize;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::collections::HashMap;
use std::process::ChildStdin;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Serialize)]
#[serde(tag = "type", rename_all_fields = "camelCase")]
pub enum Update {
    Line { run_id: String, line: String, event: Option<Event> },
    Ended { run: Run },
    /// A plan's last step ended, or it stopped early
    PlanEnded { plan_id: String, group_id: String, ok: bool, summary: String },
}

pub type Listener = Arc<dyn Fn(Update) + Send + Sync>;

/// The site profile an added agent reads: fixed field values, and logins as names of environment variables.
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

/// Seconds an agent of protocol version 2 gets to stop by itself after a cancel, before it is killed
const CANCEL_GRACE: u64 = 30;
/// Silence after which an agent that sends heartbeats is presumed stuck (it sends one every 15 s)
const SILENCE: Duration = Duration::from_secs(60);

/// The way to each running version 2 agent: its stdin, and the run's log, where what is sent to it is kept too.
struct Line {
    stdin: ChildStdin,
    log: Arc<Mutex<std::fs::File>>,
    seq: u64,
}

static LINES: LazyLock<Mutex<HashMap<String, Line>>> = LazyLock::new(|| Mutex::new(HashMap::new()));

/// Sends a message to a run's agent (docs/AGENT_PROTOCOL_V2.md) and keeps it in the run's log. False when the agent
/// can't be reached: it speaks only version 1, or it has ended.
pub fn send(run_id: &str, kind: &str, data: serde_json::Value) -> bool {
    let Ok(mut lines) = LINES.lock() else { return false };
    let Some(line) = lines.get_mut(run_id) else { return false };
    line.seq += 1;
    let message = serde_json::json!({"v": 2, "seq": line.seq, "type": kind, "id": new_id("m"), "at": now(), "data": data}).to_string();
    let sent = writeln!(line.stdin, "{message}").and_then(|_| line.stdin.flush()).is_ok();
    if sent {
        if let Ok(mut file) = line.log.lock() {
            let _ = writeln!(file, "{message}");
        }
    } else {
        lines.remove(run_id);
    }
    sent
}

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

/// The agent a run is for; empty options mean the site learner.
fn agent_of(options: &RunOptions) -> &str {
    if options.agent.is_empty() { agents::LEARNER } else { &options.agent }
}

/// Whether a run can start, and the agent it runs.
pub fn check_can_start(store: &Store, project: &Project, options: &RunOptions) -> Result<Agent> {
    let id = agent_of(options);
    let settings = store.settings()?;
    let agent = agents::list(&settings, false)?.into_iter().find(|a| a.id == id).ok_or_else(|| Error::not_found(format!("No agent {id}. See the Agents page.")))?;
    let learner = id == agents::LEARNER;
    if learner && (options.visits == 0 || options.visits > 10 || options.actions == 0 || options.actions > 500) {
        return Err(Error::invalid("Visits must be 1 to 10, and actions per visit 1 to 500."));
    }
    let wants_forms = if learner {
        options.allow_forms
    } else {
        agent.options.iter().any(|o| o.needs_consent && options.values.get(&o.name).unwrap_or(&o.default) == &serde_json::Value::Bool(true))
    };
    if wants_forms && !project.allow_forms {
        return Err(Error::invalid("This project doesn't allow submitting forms. Allow it in the project's settings first, only for a site you may test."));
    }
    // The learner and the tester share one memory of the site, so only one of them runs on a project at a time
    let shares_memory = |other: &str| other == id || (agent.builtin && agents::is_builtin(other));
    if store.running()?.iter().any(|r| r.project_id == project.id && shares_memory(&r.agent_id) && r.pid.is_some_and(pid_alive)) {
        return Err(Error::conflict(format!("{} can't start: an agent sharing its memory of the site is already running on this project.", agent.name)));
    }
    if !agents::is_enabled(&settings, id) {
        return Err(Error::not_ready(format!("{} is turned off. Turn it on in Agents.", agent.name)));
    }
    let checks = if agent.builtin { health::check(&settings).checks } else { agent.checks.clone() };
    if let Some(problem) = checks.iter().find(|c| !c.ok && c.name != "Model") {
        return Err(Error::not_ready(format!("{}: {}: {}. {}", agent.name, problem.name, problem.detail, problem.fix)));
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

/// A built-in agent's command line: the agents' `qa` CLI, which makes or updates its own project from `--url`, so the
/// app's project is the only one anybody edits. The learner takes RunOptions' own fields, the tester its values.
fn builtin_command(agent: &Agent, settings: &Settings, project: &Project, options: &RunOptions, python: &Path) -> Command {
    let dir = health::agent_dir(settings);
    let learner = agent.id == agents::LEARNER;
    let on = |name: &str, default: bool| options.values.get(name).and_then(serde_json::Value::as_bool).unwrap_or(default);
    let subcommand = match agent.id.as_str() {
        agents::LEARNER => "learn",
        agents::PLAYWRIGHT if on("repair", true) => "repair-tests",
        agents::PLAYWRIGHT => "export-tests",
        _ => "test",
    };
    let mut command = quiet_command(python);
    command
        .args(["-u", "-m", "qa_agents.cli", subcommand, &project.id, "--url", &project.url, "--json"])
        .current_dir(&dir)
        .env("PYTHONPATH", health::python_path(&dir))
        .env("QA_WORKSPACE", paths::projects_dir());
    let (headless, forms) = if learner { (options.headless, options.allow_forms) } else { (on("headless", true), on("allowForms", false)) };
    if forms {
        command.arg("--allow-forms");
    }
    for (name, value) in &project.field_values {
        command.arg("--field").arg(format!("{name}={value}"));
    }
    if subcommand == "export-tests" {
        return command; // writes files only: no browser
    }
    if !headless {
        command.arg("--watch");
    }
    // Seconds a risky action waits for a person in the app before it counts as refused; 0 refuses it at once, as before
    if let Some(seconds) = options.values.get("askBeforeRisky").and_then(serde_json::Value::as_u64).filter(|s| *s > 0) {
        command.arg("--ask-before-risky").arg(seconds.to_string());
    }
    match subcommand {
        "learn" => {
            command.args(["--visits", &options.visits.to_string(), "--actions", &options.actions.to_string()]);
        }
        "repair-tests" => {
            if let Some(actions) = options.values.get("actions").and_then(serde_json::Value::as_u64).filter(|a| (1..=500).contains(a)) {
                command.arg("--actions").arg(actions.to_string());
            }
        }
        _ => {
            if let Some(feature) = options.values.get("feature").and_then(serde_json::Value::as_str).map(str::trim).filter(|f| !f.is_empty()) {
                command.arg("--feature").arg(feature);
            }
            if on("learnFirst", false) {
                command.arg("--learn-first");
            }
            if !on("confirm", true) {
                command.arg("--no-confirm");
            }
        }
    }
    command
}

/// A project's login as the `qa` agents take it: a keyword naming a password field gives the password, any other the
/// username. Values come from the OS keychain and go only into the agent's environment.
fn login_env(project: &Project) -> Result<Vec<(&'static str, String)>> {
    let mut env = vec![];
    for keyword in &project.logins {
        if let Some(value) = secrets::read(&project.id, keyword)? {
            env.push((if keyword.to_lowercase().contains("pass") { "QA_LOGIN_PASSWORD" } else { "QA_LOGIN_USERNAME" }, value));
        }
    }
    Ok(env)
}

/// What both of a run's outputs know about it: whether the agent said a version 2 hello, and when it last printed
#[derive(Clone)]
struct Heard {
    v2: Arc<AtomicBool>,
    last: Arc<Mutex<Instant>>,
}

fn follow(source: impl Read + Send + 'static, run_id: String, log: Arc<Mutex<std::fs::File>>, seen: Arc<Mutex<Vec<Event>>>, listener: Listener, heard: Heard) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        let mut reader = BufReader::new(source);
        let mut buffer = Vec::new();
        while reader.read_until(b'\n', &mut buffer).map(|n| n > 0).unwrap_or(false) {
            let line = String::from_utf8_lossy(&buffer).trim_end_matches(['\r', '\n']).to_string();
            buffer.clear();
            if let Ok(mut file) = log.lock() {
                let _ = writeln!(file, "{line}");
            }
            if let Ok(mut last) = heard.last.lock() {
                *last = Instant::now();
            }
            if events::is_hello(&line) {
                heard.v2.store(true, Ordering::Relaxed);
            }
            let event = if heard.v2.load(Ordering::Relaxed) { events::parse_v2(&line) } else { events::parse(&line) };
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
    let run_id = new_id("r");
    std::fs::create_dir_all(paths::runs_dir())?;
    std::fs::create_dir_all(paths::projects_dir())?;
    let log_path = paths::runs_dir().join(format!("{run_id}.log"));

    let (mut command, program) = if agent.builtin {
        let mut command = builtin_command(&agent, &settings, project, options, &python);
        command.envs(login_env(project)?);
        (command, python.clone())
    } else {
        let (mut command, program) = agent_command(&agent, project, options, &python)?;
        if let Some(profile) = write_profile(project)? {
            command.env("NTESTS_PROFILE", profile);
        }
        for (n, keyword) in project.logins.iter().enumerate() {
            if let Some(value) = secrets::read(&project.id, keyword)? {
                command.env(secrets::env_name(n), value);
            }
        }
        (command, program)
    };
    command
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("LOCAL_LLM_BASE_URL", &settings.llm_url)
        // stdin stays open only for an agent that reads the orchestrator's messages: a version 1 agent reading it would wait forever
        .stdin(if agent.protocol.max >= 2 { Stdio::piped() } else { Stdio::null() })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let mut child = command.spawn().map_err(|e| Error::not_ready(format!("Could not start {}: {e}", program.display())))?;
    let pid = child.id();
    let learner = agent.id == agents::LEARNER;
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
    let heard = Heard { v2: Arc::new(AtomicBool::new(false)), last: Arc::new(Mutex::new(Instant::now())) };
    if let Some(stdin) = child.stdin.take() {
        if let Ok(mut lines) = LINES.lock() {
            lines.insert(run_id.clone(), Line { stdin, log: log.clone(), seq: 0 });
        }
        send(&run_id, "welcome", serde_json::json!({
            "run": run_id, "project": project.id, "protocol": agents::PROTOCOL.max, "dataTag": format!("ntests-{run_id}"),
        }));
    }
    let out = follow(child.stdout.take().unwrap(), run_id.clone(), log.clone(), seen.clone(), listener.clone(), heard.clone());
    let err = follow(child.stderr.take().unwrap(), run_id.clone(), log.clone(), seen.clone(), listener.clone(), heard.clone());
    watch_silence(run_id.clone(), log, seen.clone(), listener.clone(), heard);
    let db_path = db_path.to_path_buf();
    let own_words = agent.id == agents::PLAYWRIGHT;
    std::thread::spawn(move || {
        let code = child.wait().ok().and_then(|s| s.code());
        if let Ok(mut lines) = LINES.lock() {
            lines.remove(&run_id);
        }
        let _ = out.join();
        let _ = err.join();
        let summary = events::ending(&seen.lock().map(|e| e.clone()).unwrap_or_default(), code, own_words);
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

/// Says once in the run when an agent that sends heartbeats has been silent too long, as it is then likely stuck. It
/// isn't killed for that: a person can stop it, and its deadline ends it anyway.
fn watch_silence(run_id: String, log: Arc<Mutex<std::fs::File>>, seen: Arc<Mutex<Vec<Event>>>, listener: Listener, heard: Heard) {
    std::thread::spawn(move || {
        while LINES.lock().map(|l| l.contains_key(&run_id)).unwrap_or(false) {
            std::thread::sleep(Duration::from_secs(5));
            let quiet = heard.last.lock().map(|l| l.elapsed()).unwrap_or_default();
            if heard.v2.load(Ordering::Relaxed) && quiet > SILENCE {
                let line = serde_json::json!({"v": 2, "type": "error", "data": {"text": format!("The agent has said nothing for {} s, not even its heartbeat, so it may be stuck", quiet.as_secs()), "source": "ntests"}}).to_string();
                if let Ok(mut file) = log.lock() {
                    let _ = writeln!(file, "{line}");
                }
                let event = events::parse_v2(&line);
                if let (Some(e), Ok(mut all)) = (&event, seen.lock()) {
                    all.push(e.clone());
                }
                listener(Update::Line { run_id: run_id.clone(), line, event });
                return;
            }
        }
    });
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
        // A version 2 agent is asked to stop, so it ends its step and saves what it learned; killed only if it doesn't
        if send(run_id, "cancel", serde_json::json!({"reason": "stopped by a person", "graceSeconds": CANCEL_GRACE})) {
            let run_id = run_id.to_string();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_secs(CANCEL_GRACE));
                if LINES.lock().map(|l| l.contains_key(&run_id)).unwrap_or(false) {
                    kill_tree(pid);
                }
            });
        } else {
            kill_tree(pid);
        }
    }
    store.run(run_id)
}

/// The run's printed lines, from its log.
pub fn log_lines(run: &Run) -> Vec<String> {
    std::fs::read(&run.log_path).map(|b| String::from_utf8_lossy(&b).lines().map(String::from).collect()).unwrap_or_default()
}

pub fn events_of(run: &Run) -> Vec<Event> {
    events::parse_all(log_lines(run).iter().map(String::as_str))
}
