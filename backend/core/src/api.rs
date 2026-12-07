//! Everything the screens can ask for, in one place: the desktop app calls these through Tauri, and `ntests serve`
//! offers the same names over HTTP. Arguments and answers are JSON-shaped, camelCase.

use crate::findings::{self, Finding};
use crate::knowledge::{self, Site};
use crate::models::*;
use crate::plans::{self, Plan};
use crate::runner::{self, Listener};
use crate::store::{Notification, Store};
use crate::{Error, Result, agents, events::Event, health, housekeeping, paths, report, secrets};
use serde::{Deserialize, Serialize};
use serde_json::Value;

fn store() -> Result<Store> {
    Store::open_default()
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ProjectSummary {
    pub project: Project,
    pub overview: Option<knowledge::Overview>,
    pub last_run: Option<Run>,
    pub running: Option<Run>,
    pub open_findings: usize,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Understanding {
    pub overview: knowledge::Overview,
    pub pages: Vec<knowledge::Page>,
    pub flows: Vec<knowledge::Flow>,
    pub journeys: Vec<knowledge::Journey>,
    pub field_rules: Vec<knowledge::FieldRule>,
    pub test_accounts: Vec<(String, i64)>,
    pub data_flow: Vec<knowledge::DataFlow>,
    pub visits: Vec<knowledge::VisitStats>,
    pub data_checks: Vec<knowledge::DataCheck>,
    pub changes: Vec<knowledge::Change>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RunDetail {
    pub run: Run,
    pub project: Project,
    pub lines: Vec<String>,
    pub events: Vec<Event>,
    /// The runs started with it, itself included, one per agent
    pub group: Vec<Run>,
    /// The plan that started it, whose later steps show as waiting
    pub plan: Option<Plan>,
}

pub fn health() -> Result<Health> {
    Ok(health::check(&store()?.settings()?))
}

pub fn start_model(vision: bool) -> Result<()> {
    health::start_model(&store()?.settings()?, vision)
}

pub fn get_settings() -> Result<Settings> {
    store()?.settings()
}

pub fn save_settings(settings: Settings) -> Result<Settings> {
    let store = store()?;
    store.save_settings(&settings)?;
    store.settings()
}

pub fn list_projects() -> Result<Vec<ProjectSummary>> {
    let store = store()?;
    runner::recover(&store)?;
    let running = store.running()?;
    store
        .projects()?
        .into_iter()
        .map(|project| {
            let overview = Site::open(&project)?.map(|s| s.overview());
            let open_findings = findings::of_project(&store, &project)?.iter().filter(|f| f.status == "open").count();
            let last_run = store.runs(Some(&project.id), 1)?.pop();
            let now_running = running.iter().find(|r| r.project_id == project.id).cloned();
            Ok(ProjectSummary { project, overview, last_run, running: now_running, open_findings })
        })
        .collect()
}

pub fn get_project(id: String) -> Result<Project> {
    store()?.project(&id)
}

pub fn create_project(input: ProjectInput) -> Result<Project> {
    store()?.create_project(&input)
}

pub fn update_project(id: String, input: ProjectInput) -> Result<Project> {
    store()?.update_project(&id, &input)
}

/// Deletes the project's records and logins. What the agents learned and their test runs go too only when asked.
pub fn delete_project(id: String, forget_site: bool) -> Result<()> {
    let store = store()?;
    let project = store.project(&id)?;
    if store.running()?.iter().any(|r| r.project_id == id) {
        return Err(Error::conflict("Stop the project's run first."));
    }
    for keyword in &project.logins {
        secrets::delete(&id, keyword)?;
    }
    store.delete_project(&id)?;
    if forget_site {
        let _ = std::fs::remove_dir_all(paths::project_dir(&project.id));
    }
    Ok(())
}

pub fn save_login(project_id: String, keyword: String, value: String) -> Result<Project> {
    let store = store()?;
    let project = store.project(&project_id)?;
    let keyword = keyword.trim().to_lowercase();
    secrets::save(&project_id, &keyword, &value)?;
    let mut logins = project.logins;
    if !logins.contains(&keyword) {
        logins.push(keyword);
    }
    store.set_logins(&project_id, &logins)?;
    store.project(&project_id)
}

pub fn remove_login(project_id: String, keyword: String) -> Result<Project> {
    let store = store()?;
    let project = store.project(&project_id)?;
    secrets::delete(&project_id, &keyword)?;
    let logins: Vec<String> = project.logins.into_iter().filter(|k| k != &keyword).collect();
    store.set_logins(&project_id, &logins)?;
    store.project(&project_id)
}

pub fn start_run(project_id: String, options: RunOptions, listener: Listener) -> Result<Run> {
    let store = store()?;
    let project = store.project(&project_id)?;
    runner::start(&store, &paths::app_db(), &project, &options, listener)
}

pub fn stop_run(run_id: String) -> Result<Run> {
    runner::stop(&store()?, &run_id)
}

pub fn list_runs(project_id: Option<String>, limit: Option<u32>) -> Result<Vec<Run>> {
    let store = store()?;
    runner::recover(&store)?;
    store.runs(project_id.as_deref(), limit.unwrap_or(100))
}

pub fn get_run(run_id: String) -> Result<RunDetail> {
    let store = store()?;
    runner::recover(&store)?;
    let run = store.run(&run_id)?;
    let project = store.project(&run.project_id)?;
    let lines = runner::log_lines(&run);
    let events = crate::events::parse_all(lines.iter().map(String::as_str));
    let group = store.group(&run.group_id)?;
    let plan = if run.plan_id.is_empty() { None } else { store.plan(&run.plan_id).ok().map(|p| Plan { running: plans::is_running(&p.id), ..p }) };
    Ok(RunDetail { run, project, lines, events, group, plan })
}

pub fn understanding(project_id: String) -> Result<Option<Understanding>> {
    let project = store()?.project(&project_id)?;
    Ok(Site::open(&project)?.map(|site| Understanding {
        overview: site.overview(),
        pages: site.pages(),
        flows: site.flows(),
        journeys: site.journeys(),
        field_rules: site.field_rules(),
        test_accounts: site.test_accounts(),
        data_flow: site.data_flow(),
        visits: site.visits(),
        data_checks: site.data_checks(),
        changes: site.changes(),
    }))
}

pub fn observations(project_id: String, limit: u32, offset: u32) -> Result<Vec<knowledge::Observation>> {
    let project = store()?.project(&project_id)?;
    Ok(Site::open(&project)?.map(|site| site.observations(limit, offset)).unwrap_or_default())
}

pub fn list_findings(project_id: String) -> Result<Vec<Finding>> {
    let store = store()?;
    findings::of_project(&store, &store.project(&project_id)?)
}

/// What an agent run with `--ask-before-risky` is waiting for a person to allow (see agents/qa_agents/learning_agent/approvals.py).
pub fn pending_approvals(project_id: String) -> Result<Vec<Value>> {
    let dir = paths::project_dir(&store()?.project(&project_id)?.id).join("approvals");
    let Ok(entries) = std::fs::read_dir(dir) else { return Ok(vec![]) };
    Ok(entries
        .flatten()
        .filter(|e| e.path().extension().is_some_and(|x| x == "json"))
        .filter_map(|e| std::fs::read_to_string(e.path()).ok().and_then(|t| serde_json::from_str(&t).ok()))
        .collect())
}

/// A person's answer to one of them. Only to a question the agent is still asking, by its id, so nothing else can be written.
pub fn answer_approval(project_id: String, id: String, allowed: bool) -> Result<()> {
    if id.is_empty() || id.len() > 64 || !id.chars().all(|c| c.is_ascii_hexdigit()) {
        return Err(Error::invalid("No such question"));
    }
    let dir = paths::project_dir(&store()?.project(&project_id)?.id).join("approvals");
    if !dir.join(format!("{id}.json")).is_file() {
        return Err(Error::not_found("The agent is no longer asking that"));
    }
    std::fs::write(dir.join(format!("{id}.answer")), if allowed { "yes" } else { "no" })?;
    Ok(())
}

pub fn triage_finding(project_id: String, finding_id: String, status: String, note: String) -> Result<()> {
    let store = store()?;
    findings::triage(&store, &store.project(&project_id)?, &finding_id, &status, &note)
}

pub fn agent_report(project_id: String) -> Result<Option<String>> {
    Ok(Site::agent_report(&store()?.project(&project_id)?))
}

pub fn report_markdown(project_id: String) -> Result<String> {
    let store = store()?;
    report::markdown(&store, &store.project(&project_id)?)
}

/// Writes the report to the Downloads folder and returns where.
pub fn export_report(project_id: String) -> Result<String> {
    let store = store()?;
    let project = store.project(&project_id)?;
    let text = report::markdown(&store, &project)?;
    let safe: String = project.name.chars().map(|c| if c.is_alphanumeric() || c == '-' { c } else { '-' }).collect();
    let date: String = crate::store::now().chars().take(10).collect();
    let folder = dirs::download_dir().unwrap_or_else(paths::data_dir);
    let path = folder.join(format!("{safe}-test-report-{date}.md"));
    std::fs::write(&path, text)?;
    Ok(path.display().to_string())
}

pub fn data_folder() -> Result<String> {
    Ok(paths::data_dir().display().to_string())
}

pub fn notifications(limit: u32) -> Result<Vec<Notification>> {
    store()?.notifications(limit)
}

pub fn mark_notifications_read() -> Result<()> {
    store()?.mark_notifications_read()
}

pub fn clear_notifications() -> Result<()> {
    store()?.clear_notifications()
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct About {
    pub version: String,
    pub data_dir: String,
    pub os: String,
}

pub fn about() -> Result<About> {
    Ok(About { version: housekeeping::VERSION.into(), data_dir: paths::data_dir().display().to_string(), os: format!("{} {}", std::env::consts::OS, std::env::consts::ARCH) })
}

pub fn disk_use() -> Result<housekeeping::DiskUse> {
    housekeeping::disk_use(&store()?)
}

pub fn delete_old_logs(days: u32) -> Result<u32> {
    housekeeping::delete_old_logs(&store()?, days)
}

pub fn diagnostics() -> Result<String> {
    housekeeping::diagnostics(&store()?)
}

pub fn export_projects() -> Result<String> {
    housekeeping::export_projects(&store()?)
}

pub fn import_projects(text: String) -> Result<u32> {
    housekeeping::import_projects(&store()?, &text)
}

/// Every agent and whether it can run. `quick` skips asking the model, which takes up to 3 seconds when it is down.
pub fn list_plans(project_id: String) -> Result<Vec<Plan>> {
    let mut plans = store()?.plans(Some(&project_id))?;
    for plan in &mut plans {
        plan.running = plans::is_running(&plan.id);
    }
    Ok(plans)
}

pub fn save_plan(plan: Plan) -> Result<Plan> {
    plans::save(&store()?, plan)
}

pub fn delete_plan(id: String) -> Result<()> {
    if plans::is_running(&id) {
        return Err(Error::conflict("The plan is running. Stop its run first."));
    }
    store()?.delete_plan(&id)
}

/// Starts a plan and returns its first step's run.
pub fn run_plan(id: String, listener: Listener) -> Result<Run> {
    let store = store()?;
    let plan = store.plan(&id)?;
    plans::start(&store, &paths::app_db(), &plan, listener)
}

pub fn list_agents(quick: bool) -> Result<Vec<agents::Agent>> {
    agents::list(&store()?.settings()?, !quick)
}

pub fn set_agent_enabled(id: String, enabled: bool) -> Result<Vec<agents::Agent>> {
    let store = store()?;
    let mut settings = store.settings()?;
    settings.disabled_agents.retain(|d| d != &id);
    if !enabled {
        settings.disabled_agents.push(id);
    }
    store.save_settings(&settings)?;
    agents::list(&settings, false)
}

/// The folder new agents go in, made if missing, so the app can open it.
pub fn agents_folder() -> Result<String> {
    std::fs::create_dir_all(paths::agents_dir())?;
    Ok(paths::agents_dir().display().to_string())
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Args {
    #[serde(default)]
    text: String,
    #[serde(default)]
    days: u32,
    #[serde(default)]
    id: String,
    #[serde(default)]
    project_id: String,
    #[serde(default)]
    run_id: String,
    #[serde(default)]
    finding_id: String,
    #[serde(default)]
    keyword: String,
    #[serde(default)]
    value: String,
    #[serde(default)]
    status: String,
    #[serde(default)]
    note: String,
    #[serde(default)]
    vision: bool,
    #[serde(default)]
    forget_site: bool,
    #[serde(default)]
    enabled: bool,
    #[serde(default)]
    allowed: bool,
    #[serde(default)]
    quick: bool,
    #[serde(default)]
    limit: Option<u32>,
    #[serde(default)]
    offset: Option<u32>,
    input: Option<ProjectInput>,
    options: Option<RunOptions>,
    settings: Option<Settings>,
    plan: Option<Plan>,
    project_id_filter: Option<String>,
}

fn answer<T: Serialize>(result: Result<T>) -> Result<Value> {
    result.and_then(|v| serde_json::to_value(v).map_err(Error::from))
}

/// One command by name, for `ntests serve`. Same names and arguments as the Tauri commands.
pub fn dispatch(name: &str, args: Value, listener: Listener) -> Result<Value> {
    let a: Args = serde_json::from_value(args).map_err(|e| Error::invalid(format!("Arguments: {e}")))?;
    fn need<T>(v: Option<T>, what: &str) -> Result<T> {
        v.ok_or_else(|| Error::invalid(format!("Missing {what}")))
    }
    match name {
        "health" => answer(health()),
        "start_model" => answer(start_model(a.vision)),
        "get_settings" => answer(get_settings()),
        "save_settings" => answer(save_settings(need(a.settings, "settings")?)),
        "list_projects" => answer(list_projects()),
        "get_project" => answer(get_project(a.id)),
        "create_project" => answer(create_project(need(a.input, "input")?)),
        "update_project" => answer(update_project(a.id, need(a.input, "input")?)),
        "delete_project" => answer(delete_project(a.id, a.forget_site)),
        "save_login" => answer(save_login(a.project_id, a.keyword, a.value)),
        "remove_login" => answer(remove_login(a.project_id, a.keyword)),
        "start_run" => answer(start_run(a.project_id, need(a.options, "options")?, listener)),
        "stop_run" => answer(stop_run(a.run_id)),
        "list_runs" => answer(list_runs(a.project_id_filter.or((!a.project_id.is_empty()).then_some(a.project_id)), a.limit)),
        "get_run" => answer(get_run(a.run_id)),
        "understanding" => answer(understanding(a.project_id)),
        "observations" => answer(observations(a.project_id, a.limit.unwrap_or(50), a.offset.unwrap_or(0))),
        "list_findings" => answer(list_findings(a.project_id)),
        "triage_finding" => answer(triage_finding(a.project_id, a.finding_id, a.status, a.note)),
        "pending_approvals" => answer(pending_approvals(a.project_id)),
        "answer_approval" => answer(answer_approval(a.project_id, a.id, a.allowed)),
        "agent_report" => answer(agent_report(a.project_id)),
        "report_markdown" => answer(report_markdown(a.project_id)),
        "export_report" => answer(export_report(a.project_id)),
        "data_folder" => answer(data_folder()),
        "notifications" => answer(notifications(a.limit.unwrap_or(50))),
        "mark_notifications_read" => answer(mark_notifications_read()),
        "clear_notifications" => answer(clear_notifications()),
        "about" => answer(about()),
        "disk_use" => answer(disk_use()),
        "delete_old_logs" => answer(delete_old_logs(a.days)),
        "diagnostics" => answer(diagnostics()),
        "export_projects" => answer(export_projects()),
        "import_projects" => answer(import_projects(a.text)),
        "list_agents" => answer(list_agents(a.quick)),
        "list_plans" => answer(list_plans(a.project_id)),
        "save_plan" => answer(save_plan(need(a.plan, "plan")?)),
        "delete_plan" => answer(delete_plan(a.id)),
        "run_plan" => answer(run_plan(a.id, listener)),
        "set_agent_enabled" => answer(set_agent_enabled(a.id, a.enabled)),
        "agents_folder" => answer(agents_folder()),
        other => Err(Error::not_found(format!("No command {other}"))),
    }
}
