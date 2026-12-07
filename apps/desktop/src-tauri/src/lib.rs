mod commands;

use ntests_core::{runner, store::Store};
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, WindowEvent};

pub fn show_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn running_runs() -> Vec<ntests_core::models::Run> {
    Store::open_default().and_then(|s| s.running()).unwrap_or_default()
}

/// Quits, stopping runs first when asked; otherwise they would go on with no window to show them.
pub fn quit(app: &AppHandle, stop_runs: bool) {
    if stop_runs {
        if let Ok(store) = Store::open_default() {
            for run in running_runs() {
                let _ = runner::stop(&store, &run.id);
            }
        }
    }
    app.exit(0);
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // Runs left as running by a closed or crashed app are marked, so the history never shows a run that isn't going on
    if let Ok(store) = Store::open_default() {
        let _ = runner::recover(&store);
    }
    tauri::Builder::default()
        // A second copy would show a second, stale picture of the same runs: bring the first one forward instead
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| show_main(app)))
        .plugin(tauri_plugin_window_state::Builder::default().build())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
            // Scheduled plans start while the app is open, in the tray too
            ntests_core::plans::run_scheduler(ntests_core::paths::app_db(), commands::emitter(app.handle().clone()));
            let show = MenuItem::with_id(app, "show", "Show ntests", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Quit and stop runs", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &quit_item])?;
            let mut tray = TrayIconBuilder::with_id("main")
                .tooltip("ntests")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => show_main(app),
                    "quit" => quit(app, true),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                        show_main(tray.app_handle());
                    }
                });
            if let Some(icon) = app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            // Closing while agents run would leave them running unseen: the screens ask whether to stop them or keep
            // them going in the tray
            if let WindowEvent::CloseRequested { api, .. } = event {
                let running = running_runs().len();
                if running > 0 {
                    api.prevent_close();
                    let _ = window.emit("close-requested", running);
                }
            }
        })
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
            commands::answer_approval,
            commands::agent_report,
            commands::report_markdown,
            commands::export_report,
            commands::data_folder,
            commands::notifications,
            commands::mark_notifications_read,
            commands::clear_notifications,
            commands::about,
            commands::disk_use,
            commands::delete_old_logs,
            commands::diagnostics,
            commands::export_projects,
            commands::import_projects,
            commands::list_agents,
            commands::list_plans,
            commands::save_plan,
            commands::delete_plan,
            commands::run_plan,
            commands::set_agent_enabled,
            commands::agents_folder,
            commands::quit_app,
            commands::hide_to_tray,
            commands::save_text,
            commands::read_text,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
