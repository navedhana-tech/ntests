//! ntests from the command line. The same backend and data folder as the desktop app, so a project made in one shows
//! in the other, and runs started here appear in the app's history.

mod serve;

use clap::{Parser, Subcommand};
use ntests_core::events::Event;
use ntests_core::knowledge::Site;
use ntests_core::models::{Project, ProjectInput, RunOptions};
use ntests_core::runner::{self, Update};
use ntests_core::store::Store;
use ntests_core::plans::{self, Plan};
use ntests_core::{api, findings, health, housekeeping, paths, report, secrets};
use std::io::{BufRead, IsTerminal, Write};
use std::process::ExitCode;
use std::sync::{Arc, mpsc};

#[derive(Parser)]
#[command(name = "ntests", version, about = "AI agents that learn and test your website")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Check that Python, the agents and the model are ready
    Doctor,
    /// List the agents, or turn one on or off
    Agents {
        #[command(subcommand)]
        action: Option<AgentsAction>,
    },
    /// Show or change settings
    Settings {
        #[command(subcommand)]
        action: Option<SettingsAction>,
    },
    /// Manage projects: the sites under test
    Project {
        #[command(subcommand)]
        action: ProjectAction,
    },
    /// Let the agents learn and test a project's site, and stream what they do
    Run {
        project: String,
        #[arg(long)]
        visits: Option<u32>,
        #[arg(long)]
        actions: Option<u32>,
        #[arg(long)]
        headless: bool,
        /// Submit forms. The project must allow it
        #[arg(long)]
        forms: bool,
        /// Send screenshots to the model for pages with little text
        #[arg(long)]
        vision: bool,
        /// Exit 0 even when flows did not work
        #[arg(long)]
        no_fail: bool,
        /// One JSON object per line, for CI tools: each event, then the result
        #[arg(long)]
        json: bool,
        /// The agent to run, by id; the site learner when not given. See: ntests agents
        #[arg(long)]
        agent: Option<String>,
        /// An option of the agent, like --set level=AAA. Repeat for more
        #[arg(long = "set", value_name = "NAME=VALUE")]
        set: Vec<String>,
    },
    /// Saved test plans: agents run one after another, by hand, from CI or on a schedule
    Plan {
        #[command(subcommand)]
        action: PlanAction,
    },
    /// List a project's runs
    Runs { project: String },
    /// What the agents understood about a project's site
    Show { project: String },
    /// Findings to confirm, most severe first
    Findings {
        project: String,
        /// Include ones marked not a bug or fixed
        #[arg(long)]
        all: bool,
        #[arg(long)]
        json: bool,
    },
    /// Mark a finding: open, not_a_bug or fixed
    Triage {
        project: String,
        finding: String,
        status: String,
        #[arg(default_value = "")]
        note: String,
    },
    /// Write a Markdown report
    Report {
        project: String,
        #[arg(short, long)]
        output: Option<std::path::PathBuf>,
    },
    /// Offer the desktop app's commands over HTTP on 127.0.0.1, for the app in a browser and for other tools
    Serve {
        #[arg(long, default_value_t = 7450)]
        port: u16,
        /// A browser origin allowed to call it, like http://localhost:1420. Repeat for more
        #[arg(long)]
        allow_origin: Vec<String>,
        /// The token callers must send; a random one each start if not given
        #[arg(long, env = "NTESTS_TOKEN")]
        token: Option<String>,
    },
    /// Save all projects to a file a teammate can import. Logins are not included
    Export {
        #[arg(short, long)]
        output: Option<std::path::PathBuf>,
    },
    /// Add the projects in a file made by export
    Import { file: std::path::PathBuf },
    /// Versions, settings, readiness and recent runs, for a bug report. No login values
    Diagnostics,
    /// Delete run logs older than some days; the runs stay in the history
    Clean {
        #[arg(long, default_value_t = 30)]
        days: u32,
    },
}

#[derive(Subcommand)]
enum SettingsAction {
    /// Set one: python, agent-dir, llm-url, visits, actions, headless
    Set { key: String, value: String },
}

#[derive(Subcommand)]
enum PlanAction {
    List { project: String },
    /// Add a plan; each --step is an agent id, run in the order given with its default options
    Add {
        project: String,
        #[arg(long)]
        name: String,
        #[arg(long = "step", required = true)]
        steps: Vec<String>,
        /// hourly, "daily HH:MM" or "weekdays HH:MM"; runs while the app or ntests serve is open
        #[arg(long, default_value = "")]
        schedule: String,
        /// Run the next steps even when one fails
        #[arg(long)]
        keep_going: bool,
    },
    /// Run a plan now and stream every step. Exit codes as for run
    Run {
        project: String,
        plan: String,
        #[arg(long)]
        no_fail: bool,
        #[arg(long)]
        json: bool,
    },
    Remove { project: String, plan: String },
}

#[derive(Subcommand)]
enum AgentsAction {
    On { id: String },
    Off { id: String },
}

#[derive(Subcommand)]
enum ProjectAction {
    List,
    Add {
        #[arg(long)]
        name: String,
        #[arg(long)]
        url: String,
        /// local, staging or production
        #[arg(long, default_value = "staging")]
        env: String,
        /// Allow submitting forms. Only for a site you may test
        #[arg(long)]
        forms: bool,
    },
    Remove { project: String },
    /// Keep a test login value for fields matching the keyword, in the OS keychain. The value is read from stdin
    Login { project: String, keyword: String },
    /// Forget a test login
    Logout { project: String, keyword: String },
}

fn fail(message: impl std::fmt::Display) -> ExitCode {
    eprintln!("error: {message}");
    ExitCode::from(1)
}

fn color(code: &str, text: &str) -> String {
    if std::io::stdout().is_terminal() { format!("\x1b[{code}m{text}\x1b[0m") } else { text.to_string() }
}

fn show(event: &Event) {
    let verdict = |v: &Option<String>| match v.as_deref() {
        Some("worked") => color("32", "worked"),
        Some("did_not_work") => color("31", "did not work"),
        Some("unclear") => color("33", "unclear"),
        _ => String::new(),
    };
    match event.kind.as_str() {
        "visit" => println!("\n{}", color("1", &format!("== {} ==", event.text))),
        "flow_started" => println!("  {} [{}] {}", if event.replay { "check" } else { "try  " }, event.importance.unwrap_or(0), event.text),
        "flow_result" => println!("        {} {}", event.text, verdict(&event.verdict)),
        "understood" => println!("        {} {}{}", color("36", "understood:"), event.text, event.rule.as_ref().map(|r| format!(" | rule: {r}")).unwrap_or_default()),
        "refused" => println!("        {} {}", color("33", "refused:"), event.text),
        "page_understood" => println!("  {} {}", color("2", "read"), event.text),
        "page_opened" => println!("  {} {}", color("2", "open"), event.text),
        "journey" | "experiment" => println!("  {} {}", color("35", &event.kind), event.text),
        "overview" => println!("  {} {}", color("1", "site:"), event.text),
        "finding" => println!(
            "  {} {}{}",
            color("31", &format!("found ({}):", event.severity.as_deref().unwrap_or("medium"))),
            event.text,
            event.page.as_ref().map(|p| format!(" on {p}")).unwrap_or_default()
        ),
        "fatal" | "error" => println!("  {} {}", color("31", "error:"), event.text),
        "summary" | "output" => {}
        _ => println!("  {}", event.text),
    }
}

struct RunArgs {
    visits: Option<u32>,
    actions: Option<u32>,
    headless: bool,
    forms: bool,
    vision: bool,
    no_fail: bool,
    json: bool,
    agent: Option<String>,
    set: Vec<String>,
}

/// Exit codes for CI: 0 all worked, 1 the run failed, 2 flows did not work or an agent reported a high finding, 3 a flow
/// that worked before broke.
fn run(store: &Store, project: &Project, args: RunArgs) -> ExitCode {
    let settings = store.settings().unwrap_or_default();
    let options = RunOptions {
        visits: args.visits.unwrap_or(settings.default_visits),
        actions: args.actions.unwrap_or(settings.default_actions),
        headless: args.headless || settings.default_headless,
        allow_forms: args.forms,
        vision: args.vision,
        agent: args.agent.clone().unwrap_or_default(),
        values: args
            .set
            .iter()
            .filter_map(|pair| pair.split_once('='))
            // A number or true/false as such, anything else as text
            .map(|(k, v)| (k.to_string(), serde_json::from_str(v).unwrap_or_else(|_| serde_json::Value::String(v.into()))))
            .collect(),
        group_id: String::new(),
        plan_id: String::new(),
    };
    if let Some(bad) = args.set.iter().find(|p| !p.contains('=')) {
        return fail(format!("--set takes NAME=VALUE, not {bad}"));
    }
    let (sender, receiver) = mpsc::channel();
    let listener: runner::Listener = Arc::new(move |update| {
        let _ = sender.send(update);
    });
    let started = match runner::start(store, &paths::app_db(), project, &options, listener) {
        Ok(run) => run,
        Err(e) => return fail(e),
    };
    if args.json {
        println!("{}", serde_json::json!({ "type": "Started", "run": started }));
    } else {
        if started.agent_id == ntests_core::agents::LEARNER {
            println!("Run {} of {} ({} visits, up to {} actions each). Log: {}", started.id, project.name, options.visits, options.actions, started.log_path);
        } else {
            println!("Run {} of {} by {}. Log: {}", started.id, project.name, started.agent_id, started.log_path);
        }
    }
    let run_id = started.id.clone();
    let _ = ctrlc::set_handler(move || {
        if let Ok(store) = Store::open_default() {
            let _ = runner::stop(&store, &run_id);
        }
        eprintln!("\nStopped. What the agents learned so far is kept.");
        std::process::exit(130);
    });
    follow(receiver, store, project, args.json, args.no_fail, false)
}

/// Prints a run's or a whole plan's updates as they come, and gives the exit code for CI: 0 all worked, 1 a run
/// failed, 2 flows did not work or an agent reported a high finding, 3 a flow that worked before broke.
fn follow(receiver: mpsc::Receiver<Update>, store: &Store, project: &Project, json: bool, no_fail: bool, plan: bool) -> ExitCode {
    let (mut broken, mut regressions, mut failed, mut finished) = (0, 0, false, false);
    for update in receiver {
        match update {
            Update::Line { event: Some(event), .. } => {
                // A high finding an agent reported stops CI like a flow that did not work
                let high_finding = event.kind == "finding" && event.severity.as_deref() == Some("high");
                if high_finding || event.kind == "flow_result" && event.verdict.as_deref() == Some("did_not_work") {
                    broken += 1;
                }
                if json {
                    println!("{}", serde_json::json!({ "type": "Event", "event": event }));
                } else {
                    show(&event);
                }
            }
            Update::Line { .. } => {}
            Update::Ended { run } => {
                let found = findings::of_project(store, project).unwrap_or_default();
                let broke: Vec<_> = found.iter().filter(|f| f.kind == "regression" && f.status == "open" && f.agent == run.agent_id).collect();
                if json {
                    println!("{}", serde_json::json!({ "type": "Ended", "run": run, "brokenThisRun": broken, "regressions": broke }));
                } else {
                    println!("\n{} {}: {}", run.agent_id, run.status, run.summary);
                    for r in &broke {
                        println!("  {} {}", color("31", "regression:"), r.title);
                    }
                }
                regressions += broke.len();
                failed |= run.status != "completed";
                if !plan {
                    finished = true;
                    break;
                }
            }
            Update::PlanEnded { ok, summary, .. } => {
                if json {
                    println!("{}", serde_json::json!({ "type": "PlanEnded", "ok": ok, "summary": summary }));
                } else {
                    println!("\nplan {}:\n{summary}", if ok { "finished" } else { "stopped early" });
                }
                failed |= !ok;
                finished = true;
                break;
            }
        }
    }
    if failed || !finished {
        return ExitCode::from(1);
    }
    match (no_fail, regressions, broken) {
        (true, _, _) | (false, 0, 0) => ExitCode::SUCCESS,
        (false, 1.., _) => ExitCode::from(3),
        _ => ExitCode::from(2),
    }
}

/// Runs a plan's steps in order, streaming each like `ntests run`.
fn run_plan(store: &Store, project: &Project, plan: &Plan, json: bool, no_fail: bool) -> ExitCode {
    let (sender, receiver) = mpsc::channel();
    let listener: runner::Listener = Arc::new(move |update| {
        let _ = sender.send(update);
    });
    let first = match plans::start(store, &paths::app_db(), plan, listener) {
        Ok(run) => run,
        Err(e) => return fail(e),
    };
    if json {
        println!("{}", serde_json::json!({ "type": "Started", "plan": plan, "run": first }));
    } else {
        println!("Plan {} on {}: {} steps", plan.name, project.name, plan.steps.len());
    }
    let plan_id = plan.id.clone();
    let _ = ctrlc::set_handler(move || {
        if let Ok(store) = Store::open_default() {
            for run in store.running().unwrap_or_default().into_iter().filter(|r| r.plan_id == plan_id) {
                let _ = runner::stop(&store, &run.id);
            }
        }
        eprintln!("\nStopped the plan. What the agents learned so far is kept.");
        std::process::exit(130);
    });
    follow(receiver, store, project, json, no_fail, true)
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let store = match Store::open_default() {
        Ok(s) => s,
        Err(e) => return fail(e),
    };
    let _ = runner::recover(&store);
    let project_named = |name: &str| store.find_project(name);
    match cli.command {
        Command::Doctor => {
            let report = health::check(&store.settings().unwrap_or_default());
            for check in &report.checks {
                let fix = if check.fix.is_empty() { String::new() } else { format!("\n            {}", check.fix) };
                println!("{} {:<7} {}{}", if check.ok { color("32", "ok ") } else { color("31", "no ") }, check.name, check.detail, fix);
            }
            println!("Data folder: {}", report.data_dir);
            if report.ready { ExitCode::SUCCESS } else { ExitCode::from(1) }
        }
        Command::Agents { action } => {
            let listed = match action {
                Some(AgentsAction::On { id }) => api::set_agent_enabled(id, true),
                Some(AgentsAction::Off { id }) => api::set_agent_enabled(id, false),
                None => api::list_agents(false),
            };
            let agents = match listed {
                Ok(a) => a,
                Err(e) => return fail(e),
            };
            for a in &agents {
                let state = if a.command.is_empty() { color("31", "error") } else if !a.enabled { color("2", "off  ") } else if a.ready { color("32", "ready") } else { color("31", "no   ") };
                println!("{state} {:<14} {:<22} {}", a.id, a.name, a.folder);
                for c in a.checks.iter().filter(|c| !c.ok) {
                    println!("        {} {}: {} {}", color("31", "no"), c.name, c.detail, c.fix);
                }
            }
            println!("Add an agent: a folder with an agent.json in {}", paths::agents_dir().display());
            ExitCode::SUCCESS
        }
        Command::Settings { action } => {
            let mut settings = store.settings().unwrap_or_default();
            if let Some(SettingsAction::Set { key, value }) = action {
                match key.as_str() {
                    "python" => settings.python = value,
                    "agent-dir" => settings.agent_dir = value,
                    "llm-url" => settings.llm_url = value,
                    "visits" => settings.default_visits = value.parse().unwrap_or(settings.default_visits),
                    "actions" => settings.default_actions = value.parse().unwrap_or(settings.default_actions),
                    "headless" => settings.default_headless = value == "true",
                    other => return fail(format!("Unknown setting {other}")),
                }
                if let Err(e) = store.save_settings(&settings) {
                    return fail(e);
                }
            }
            println!("{}", serde_json::to_string_pretty(&settings).unwrap());
            ExitCode::SUCCESS
        }
        Command::Project { action } => match action {
            ProjectAction::List => {
                for p in store.projects().unwrap_or_default() {
                    let known = Site::open(&p).ok().flatten().map(|s| s.overview());
                    let what = known.map_or("not visited yet".to_string(), |o| format!("{} pages, {} flows work, {} did not", o.pages, o.flows_worked, o.flows_broken));
                    println!("{:<20} {:<40} {:<10} {}", p.name, p.url, p.environment, what);
                }
                ExitCode::SUCCESS
            }
            ProjectAction::Add { name, url, env, forms } => {
                match store.create_project(&ProjectInput { name, url, environment: env, allow_forms: forms, ..Default::default() }) {
                    Ok(p) => {
                        println!("Added {} ({})", p.name, p.id);
                        ExitCode::SUCCESS
                    }
                    Err(e) => fail(e),
                }
            }
            ProjectAction::Remove { project } => match project_named(&project).and_then(|p| store.delete_project(&p.id)) {
                Ok(()) => ExitCode::SUCCESS,
                Err(e) => fail(e),
            },
            ProjectAction::Login { project, keyword } => {
                let project = match project_named(&project) {
                    Ok(p) => p,
                    Err(e) => return fail(e),
                };
                eprint!("Value for fields matching \"{keyword}\" (kept in the OS keychain): ");
                let _ = std::io::stderr().flush();
                let mut value = String::new();
                let _ = std::io::stdin().lock().read_line(&mut value);
                if let Err(e) = secrets::save(&project.id, &keyword, value.trim_end_matches(['\r', '\n'])) {
                    return fail(e);
                }
                let mut logins = project.logins.clone();
                if !logins.iter().any(|k| k.eq_ignore_ascii_case(&keyword)) {
                    logins.push(keyword.to_lowercase());
                }
                match store.set_logins(&project.id, &logins) {
                    Ok(()) => ExitCode::SUCCESS,
                    Err(e) => fail(e),
                }
            }
            ProjectAction::Logout { project, keyword } => {
                let project = match project_named(&project) {
                    Ok(p) => p,
                    Err(e) => return fail(e),
                };
                let _ = secrets::delete(&project.id, &keyword);
                let logins: Vec<String> = project.logins.into_iter().filter(|k| !k.eq_ignore_ascii_case(&keyword)).collect();
                match store.set_logins(&project.id, &logins) {
                    Ok(()) => ExitCode::SUCCESS,
                    Err(e) => fail(e),
                }
            }
        },
        Command::Run { project, visits, actions, headless, forms, vision, no_fail, json, agent, set } => match project_named(&project) {
            Ok(p) => run(&store, &p, RunArgs { visits, actions, headless, forms, vision, no_fail, json, agent, set }),
            Err(e) => fail(e),
        },
        Command::Plan { action } => {
            let name = match &action {
                PlanAction::List { project } | PlanAction::Add { project, .. } | PlanAction::Run { project, .. } | PlanAction::Remove { project, .. } => project,
            };
            let project = match project_named(name) {
                Ok(p) => p,
                Err(e) => return fail(e),
            };
            let plan_named = |name: &str| {
                store.plans(Some(&project.id)).unwrap_or_default().into_iter().find(|p| p.name.eq_ignore_ascii_case(name) || p.id == name)
            };
            match action {
                PlanAction::List { .. } => {
                    for plan in store.plans(Some(&project.id)).unwrap_or_default() {
                        let steps: Vec<&str> = plan.steps.iter().map(|s| if s.agent.is_empty() { "learning" } else { s.agent.as_str() }).collect();
                        let when = if plan.schedule.is_empty() { "by hand" } else { plan.schedule.as_str() };
                        println!("{:<20} {:<16} {}  last: {}", plan.name, when, steps.join(" -> "), plan.last_started_at.as_deref().unwrap_or("never"));
                    }
                    ExitCode::SUCCESS
                }
                PlanAction::Add { name, steps, schedule, keep_going, .. } => {
                    let settings = store.settings().unwrap_or_default();
                    let steps = steps
                        .into_iter()
                        .map(|agent| RunOptions { agent, visits: settings.default_visits, actions: settings.default_actions, headless: true, ..Default::default() })
                        .collect();
                    let plan = Plan { id: String::new(), project_id: project.id.clone(), name, steps, schedule, stop_on_failure: !keep_going, last_started_at: None, created_at: String::new(), running: false };
                    match plans::save(&store, plan) {
                        Ok(p) => {
                            println!("Added plan {} ({})", p.name, p.id);
                            ExitCode::SUCCESS
                        }
                        Err(e) => fail(e),
                    }
                }
                PlanAction::Run { plan, no_fail, json, .. } => match plan_named(&plan) {
                    Some(plan) => run_plan(&store, &project, &plan, json, no_fail),
                    None => fail(format!("No plan named {plan} in {}", project.name)),
                },
                PlanAction::Remove { plan, .. } => match plan_named(&plan).map(|p| store.delete_plan(&p.id)) {
                    Some(Ok(())) => ExitCode::SUCCESS,
                    Some(Err(e)) => fail(e),
                    None => fail(format!("No plan named {plan} in {}", project.name)),
                },
            }
        }
        Command::Runs { project } => {
            let project = match project_named(&project) {
                Ok(p) => p,
                Err(e) => return fail(e),
            };
            for r in store.runs(Some(&project.id), 50).unwrap_or_default() {
                println!("{}  {:<15} {:<11} {}", r.started_at, r.agent_id, r.status, r.summary);
            }
            ExitCode::SUCCESS
        }
        Command::Show { project } => {
            let project = match project_named(&project) {
                Ok(p) => p,
                Err(e) => return fail(e),
            };
            let Ok(Some(site)) = Site::open(&project) else {
                println!("The agents have not visited {} yet. Start with: ntests run \"{}\"", project.url, project.name);
                return ExitCode::SUCCESS;
            };
            let o = site.overview();
            println!("{}\n", if o.purpose.is_empty() { "Not described yet." } else { &o.purpose });
            println!(
                "Visits {}  pages {}  flows work {}  did not work {}  unclear {}  not tried {}  need login {}",
                o.visits, o.pages, o.flows_worked, o.flows_broken, o.flows_unclear, o.flows_untried, o.needs_login
            );
            for j in site.journeys() {
                let verdict = if j.verdict.is_empty() { "not run yet".to_string() } else { j.verdict.replace('_', " ") };
                println!("journey: {} [{verdict}]", j.steps.join(" -> "));
            }
            for rule in &o.rules {
                println!("rule: {rule}");
            }
            ExitCode::SUCCESS
        }
        Command::Findings { project, all, json } => {
            let project = match project_named(&project) {
                Ok(p) => p,
                Err(e) => return fail(e),
            };
            let list: Vec<_> = findings::of_project(&store, &project).unwrap_or_default().into_iter().filter(|f| all || f.status == "open").collect();
            if json {
                println!("{}", serde_json::to_string_pretty(&list).unwrap());
            } else {
                for f in &list {
                    println!("{} {:<6} {:<9} {:<15} {}\n         {}", f.id, f.severity, f.status, f.agent, f.title, f.evidence);
                }
                println!("{} findings", list.len());
            }
            ExitCode::SUCCESS
        }
        Command::Triage { project, finding, status, note } => match project_named(&project).and_then(|p| ntests_core::findings::triage(&store, &p, &finding, &status, &note)) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => fail(e),
        },
        Command::Export { output } => match housekeeping::export_projects(&store) {
            Ok(text) => match output {
                Some(path) => match std::fs::write(&path, text) {
                    Ok(()) => {
                        println!("Wrote {}", path.display());
                        ExitCode::SUCCESS
                    }
                    Err(e) => fail(e),
                },
                None => {
                    println!("{text}");
                    ExitCode::SUCCESS
                }
            },
            Err(e) => fail(e),
        },
        Command::Import { file } => match std::fs::read_to_string(&file).map_err(ntests_core::Error::from).and_then(|t| housekeeping::import_projects(&store, &t)) {
            Ok(added) => {
                println!("Added {added} projects");
                ExitCode::SUCCESS
            }
            Err(e) => fail(e),
        },
        Command::Diagnostics => match housekeeping::diagnostics(&store) {
            Ok(text) => {
                print!("{text}");
                ExitCode::SUCCESS
            }
            Err(e) => fail(e),
        },
        Command::Clean { days } => match housekeeping::delete_old_logs(&store, days) {
            Ok(n) => {
                println!("Deleted {n} run logs older than {days} days");
                ExitCode::SUCCESS
            }
            Err(e) => fail(e),
        },
        Command::Serve { port, allow_origin, token } => match serve::serve(port, allow_origin, token) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => fail(e),
        },
        Command::Report { project, output } => {
            let text = match project_named(&project).and_then(|p| report::markdown(&store, &p)) {
                Ok(t) => t,
                Err(e) => return fail(e),
            };
            match output {
                Some(path) => match std::fs::write(&path, text) {
                    Ok(()) => {
                        println!("Wrote {}", path.display());
                        ExitCode::SUCCESS
                    }
                    Err(e) => fail(e),
                },
                None => {
                    print!("{text}");
                    ExitCode::SUCCESS
                }
            }
        }
    }
}
