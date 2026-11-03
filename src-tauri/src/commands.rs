//! The Tauri side of ntests-core's api: the same commands `ntests serve` offers over HTTP.

use ntests_core::api::{self, ProjectSummary, RunDetail, Understanding};
use ntests_core::findings::Finding;
use ntests_core::knowledge::Observation;
use ntests_core::models::*;
use ntests_core::runner::Update;
use ntests_core::Result;
use std::sync::Arc;
use tauri::{AppHandle, Emitter};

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

#[tauri::command]
pub fn start_run(app: AppHandle, project_id: String, options: RunOptions) -> Result<Run> {
    api::start_run(project_id, options, Arc::new(move |update: Update| {
        let _ = app.emit("run-update", &update);
    }))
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
