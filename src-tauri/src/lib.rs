mod commands;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // Runs left as running by a closed or crashed app are marked, so the history never shows a run that isn't going on
    if let Ok(store) = ntests_core::store::Store::open_default() {
        let _ = ntests_core::runner::recover(&store);
    }
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![
            commands::health,
            commands::start_model,
            commands::get_settings,
            commands::save_settings,
            commands::list_projects,
            commands::get_project,
            commands::create_project,
            commands::update_project,
            commands::delete_project,
            commands::save_login,
            commands::remove_login,
            commands::start_run,
            commands::stop_run,
            commands::list_runs,
            commands::get_run,
            commands::understanding,
            commands::observations,
            commands::list_findings,
            commands::triage_finding,
            commands::agent_report,
            commands::report_markdown,
            commands::export_report,
            commands::data_folder,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
