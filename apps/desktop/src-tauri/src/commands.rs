//! The Tauri side of ntests-core's api: the same commands `ntests serve` offers over HTTP.

use ntests_core::api::{self, ProjectSummary, RunDetail, Understanding};
use ntests_core::findings::Finding;
use ntests_core::knowledge::Observation;
use ntests_core::models::*;
use ntests_core::runner::Update;
use ntests_core::Result;
use std::sync::Arc;
use ntests_core::housekeeping::DiskUse;
use ntests_core::store::Notification;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_notification::NotificationExt;

#[tauri::command]
pub fn health() -> Result<Health> {
    api::health()
}

#[tauri::command]
pub fn start_model(vision: bool) -> Result<()> {
    api::start_model(vision)
}

#[tauri::command]
pub fn get_settings() -> Result<Settings> {
    api::get_settings()
}

#[tauri::command]
pub fn save_settings(settings: Settings) -> Result<Settings> {
    api::save_settings(settings)
}

#[tauri::command]
pub fn list_projects() -> Result<Vec<ProjectSummary>> {
    api::list_projects()
}

#[tauri::command]
pub fn get_project(id: String) -> Result<Project> {
    api::get_project(id)
}

#[tauri::command]
pub fn create_project(input: ProjectInput) -> Result<Project> {
    api::create_project(input)
}

#[tauri::command]
pub fn update_project(id: String, input: ProjectInput) -> Result<Project> {
    api::update_project(id, input)
}

#[tauri::command]
pub fn delete_project(id: String, forget_site: bool) -> Result<()> {
    api::delete_project(id, forget_site)
}

#[tauri::command]
pub fn save_login(project_id: String, keyword: String, value: String) -> Result<Project> {
    api::save_login(project_id, keyword, value)
}

#[tauri::command]
pub fn remove_login(project_id: String, keyword: String) -> Result<Project> {
    api::remove_login(project_id, keyword)
}

/// Hands every run's lines and end to the window, with a desktop notification for an end.
pub fn emitter(app: AppHandle) -> ntests_core::runner::Listener {
    Arc::new(move |update: Update| {
        if let Update::Ended { run } = &update {
            notify_os(&app, run);
        }
        let _ = app.emit("run-update", &update);
    })
}

#[tauri::command]
pub fn start_run(app: AppHandle, project_id: String, options: RunOptions) -> Result<Run> {
    api::start_run(project_id, options, emitter(app))
}

#[tauri::command]
pub fn list_plans(project_id: String) -> Result<Vec<ntests_core::plans::Plan>> {
    api::list_plans(project_id)
}

#[tauri::command]
pub fn save_plan(plan: ntests_core::plans::Plan) -> Result<ntests_core::plans::Plan> {
    api::save_plan(plan)
}

#[tauri::command]
pub fn delete_plan(id: String) -> Result<()> {
    api::delete_plan(id)
}

#[tauri::command]
pub fn run_plan(app: AppHandle, id: String) -> Result<Run> {
    api::run_plan(id, emitter(app))
}

/// The run's notification on the desktop too, when the window isn't in front, as runs take minutes.
fn notify_os(app: &AppHandle, run: &Run) {
    let in_front = app.get_webview_window("main").is_some_and(|w| w.is_focused().unwrap_or(false) && w.is_visible().unwrap_or(false));
    if in_front {
        return;
    }
    let Some(note) = api::notifications(5).ok().and_then(|all| all.into_iter().find(|n| n.run_id.as_deref() == Some(&run.id))) else { return };
    let _ = app.notification().builder().title(&note.title).body(&note.body).show();
}

#[tauri::command]
pub fn notifications(limit: u32) -> Result<Vec<Notification>> {
    api::notifications(limit)
}

#[tauri::command]
pub fn mark_notifications_read() -> Result<()> {
    api::mark_notifications_read()
}

#[tauri::command]
pub fn clear_notifications() -> Result<()> {
    api::clear_notifications()
}

#[tauri::command]
pub fn about() -> Result<api::About> {
    api::about()
}

#[tauri::command]
pub fn disk_use() -> Result<DiskUse> {
    api::disk_use()
}

#[tauri::command]
pub fn delete_old_logs(days: u32) -> Result<u32> {
    api::delete_old_logs(days)
}

#[tauri::command]
pub fn diagnostics() -> Result<String> {
    api::diagnostics()
}

#[tauri::command]
pub fn export_projects() -> Result<String> {
    api::export_projects()
}

#[tauri::command]
pub fn import_projects(text: String) -> Result<u32> {
    api::import_projects(text)
}

#[tauri::command]
pub async fn list_agents(quick: bool) -> Result<Vec<ntests_core::agents::Agent>> {
    // Asks the model unless quick, which can take a few seconds, so off the main thread
    api::list_agents(quick)
}

#[tauri::command]
pub fn set_agent_enabled(id: String, enabled: bool) -> Result<Vec<ntests_core::agents::Agent>> {
    api::set_agent_enabled(id, enabled)
}

#[tauri::command]
pub fn agents_folder() -> Result<String> {
    api::agents_folder()
}

#[tauri::command]
pub fn quit_app(app: AppHandle, stop_runs: bool) {
    crate::quit(&app, stop_runs);
}

const TEXT_FILES: [&str; 4] = ["json", "md", "txt", "log"];

fn text_file(path: &str) -> Result<std::path::PathBuf> {
    let path = std::path::PathBuf::from(path);
    let kind = path.extension().and_then(|e| e.to_str()).map(str::to_lowercase).unwrap_or_default();
    if !TEXT_FILES.contains(&kind.as_str()) {
        return Err(ntests_core::Error::invalid("Only .json, .md, .txt and .log files."));
    }
    Ok(path)
}

/// Writes text to a file the user picked in the save dialog. Only text files, so the screens can't write anything else.
#[tauri::command]
pub fn save_text(path: String, text: String) -> Result<()> {
    Ok(std::fs::write(text_file(&path)?, text)?)
}

/// Reads a text file the user picked in the open dialog, up to 5 MB.
#[tauri::command]
pub fn read_text(path: String) -> Result<String> {
    let path = text_file(&path)?;
    if std::fs::metadata(&path)?.len() > 5 * 1024 * 1024 {
        return Err(ntests_core::Error::invalid("That file is too large."));
    }
    Ok(std::fs::read_to_string(path)?)
}

/// Keeps the app and its runs going with the window hidden; the tray icon brings it back.
#[tauri::command]
pub fn hide_to_tray(window: tauri::WebviewWindow) -> Result<()> {
    window.hide().map_err(|e| ntests_core::Error::internal(e.to_string()))
}

#[tauri::command]
pub fn stop_run(run_id: String) -> Result<Run> {
    api::stop_run(run_id)
}

#[tauri::command]
pub fn list_runs(project_id: Option<String>, limit: Option<u32>) -> Result<Vec<Run>> {
    api::list_runs(project_id, limit)
}

#[tauri::command]
pub fn get_run(run_id: String) -> Result<RunDetail> {
    api::get_run(run_id)
}

#[tauri::command]
pub fn understanding(project_id: String) -> Result<Option<Understanding>> {
    api::understanding(project_id)
}

#[tauri::command]
pub fn observations(project_id: String, limit: u32, offset: u32) -> Result<Vec<Observation>> {
    api::observations(project_id, limit, offset)
}

#[tauri::command]
pub fn list_findings(project_id: String) -> Result<Vec<Finding>> {
    api::list_findings(project_id)
}

#[tauri::command]
pub fn answer_approval(project_id: String, id: String, allowed: bool) -> Result<()> {
    api::answer_approval(project_id, id, allowed)
}

#[tauri::command]
pub fn triage_finding(project_id: String, finding_id: String, status: String, note: String) -> Result<()> {
    api::triage_finding(project_id, finding_id, status, note)
}

#[tauri::command]
pub fn agent_report(project_id: String) -> Result<Option<String>> {
    api::agent_report(project_id)
}

#[tauri::command]
pub fn report_markdown(project_id: String) -> Result<String> {
    api::report_markdown(project_id)
}

#[tauri::command]
pub fn export_report(project_id: String) -> Result<String> {
    api::export_report(project_id)
}

#[tauri::command]
pub fn data_folder() -> Result<String> {
    api::data_folder()
}
