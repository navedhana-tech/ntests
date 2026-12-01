//! Looking after the app's own data: what it takes on disk, clearing old run logs, diagnostics for a bug report, and
//! projects moved between machines. Secrets never leave the keychain through any of these.

use crate::models::{Project, ProjectInput};
use crate::store::Store;
use crate::{Error, Result, health, paths};
use serde::{Deserialize, Serialize};
use std::path::Path;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

fn size_of(path: &Path) -> u64 {
    let Ok(meta) = std::fs::symlink_metadata(path) else { return 0 };
    if meta.is_file() {
        return meta.len();
    }
    std::fs::read_dir(path).map(|entries| entries.filter_map(|e| e.ok()).map(|e| size_of(&e.path())).sum()).unwrap_or(0)
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DiskUse {
    pub data_dir: String,
    pub total_bytes: u64,
    pub run_logs_bytes: u64,
    pub run_logs: u32,
    /// (project name, bytes of what the agents keep about its site)
    pub sites: Vec<(String, u64)>,
}

pub fn disk_use(store: &Store) -> Result<DiskUse> {
    let sites = store
        .projects()?
        .iter()
        .map(|p: &Project| (p.name.clone(), paths::site_dir(&p.url).map(|d| size_of(&d)).unwrap_or(0)))
        .collect();
    let run_logs = std::fs::read_dir(paths::runs_dir()).map(|e| e.count() as u32).unwrap_or(0);
    Ok(DiskUse {
        data_dir: paths::data_dir().display().to_string(),
        total_bytes: size_of(&paths::data_dir()),
        run_logs_bytes: size_of(&paths::runs_dir()),
        run_logs,
        sites,
    })
}

/// Deletes the logs of ended runs older than the given days. The runs stay in the history, without their lines.
pub fn delete_old_logs(store: &Store, older_than_days: u32) -> Result<u32> {
    let cutoff = chrono::Local::now() - chrono::Duration::days(older_than_days as i64);
    let mut deleted = 0;
    for run in store.runs(None, u32::MAX)? {
        let ended = run.ended_at.as_deref().and_then(|t| chrono::DateTime::parse_from_rfc3339(t).ok());
        if run.status != "running" && ended.is_some_and(|t| t < cutoff) && std::fs::remove_file(&run.log_path).is_ok() {
            deleted += 1;
        }
    }
    Ok(deleted)
}

/// What a bug report needs: versions, settings without secrets, readiness, and recent runs with their last lines.
/// Logins aren't in it, as the app never holds them outside the keychain; which fields have one is shown, not values.
pub fn diagnostics(store: &Store) -> Result<String> {
    let settings = store.settings()?;
    let health = health::check(&settings);
    let mut out = format!("ntests {VERSION} on {} {}\nData folder: {}\n\n", std::env::consts::OS, std::env::consts::ARCH, paths::data_dir().display());
    out += &format!("Settings: {}\n\nReadiness:\n", serde_json::to_string(&settings)?);
    for c in &health.checks {
        out += &format!("- {} {}: {}\n", if c.ok { "ok" } else { "NOT OK" }, c.name, c.detail);
    }
    out += "\nProjects:\n";
    for p in store.projects()? {
        out += &format!("- {} ({}) {} forms={} logins for: {}\n", p.name, p.environment, p.url, p.allow_forms, p.logins.join(", "));
    }
    out += "\nRecent runs:\n";
    for run in store.runs(None, 5)? {
        out += &format!("- {} {} {} exit={:?}: {}\n", run.started_at, run.id, run.status, run.exit_code, run.summary);
        let lines = crate::runner::log_lines(&run);
        for line in lines.iter().rev().take(12).rev() {
            out += &format!("    | {line}\n");
        }
    }
    Ok(out)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ProjectsFile {
    pub ntests: String,
    pub projects: Vec<ProjectInput>,
    /// Field keywords that need a login, for the person importing to fill in their own
    #[serde(default)]
    pub logins_needed: Vec<Vec<String>>,
}

/// Projects as a file to share: settings only. Logins stay in each person's keychain, so only their keywords go along.
pub fn export_projects(store: &Store) -> Result<String> {
    let projects = store.projects()?;
    let file = ProjectsFile {
        ntests: VERSION.into(),
        logins_needed: projects.iter().map(|p| p.logins.clone()).collect(),
        projects: projects
            .into_iter()
            .map(|p| ProjectInput { name: p.name, url: p.url, environment: p.environment, allow_forms: p.allow_forms, field_values: p.field_values, notes: p.notes })
            .collect(),
    };
    Ok(serde_json::to_string_pretty(&file)?)
}

/// Adds the projects in a shared file, skipping any with the same name and address as one already here.
/// Returns how many were added.
pub fn import_projects(store: &Store, text: &str) -> Result<u32> {
    let file: ProjectsFile = serde_json::from_str(text).map_err(|e| Error::invalid(format!("Not an ntests projects file: {e}")))?;
    let existing = store.projects()?;
    let mut added = 0;
    for (n, input) in file.projects.iter().enumerate() {
        if existing.iter().any(|p| p.name.eq_ignore_ascii_case(&input.name) && p.url == input.url) {
            continue;
        }
        let project = store.create_project(input)?;
        if let Some(keywords) = file.logins_needed.get(n).filter(|k| !k.is_empty()) {
            // Noted for the person to fill in; the values were never in the file
            let note = format!("{}{}Needs a test login for: {}", project.notes, if project.notes.is_empty() { "" } else { "\n" }, keywords.join(", "));
            store.update_project(&project.id, &ProjectInput { notes: note, ..input.clone() })?;
        }
        added += 1;
    }
    Ok(added)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projects_travel_without_their_logins_and_are_not_added_twice() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(&dir.path().join("app.db")).unwrap();
        let shop = store
            .create_project(&ProjectInput { name: "Shop".into(), url: "https://shop.test/".into(), environment: "staging".into(), ..Default::default() })
            .unwrap();
        store.set_logins(&shop.id, &["password".into()]).unwrap();
        let file = export_projects(&store).unwrap();
        assert!(file.contains("password") && !file.contains("secret"), "the keyword goes along, never a value");

        let other = Store::open(&dir.path().join("other.db")).unwrap();
        assert_eq!(import_projects(&other, &file).unwrap(), 1);
        assert_eq!(import_projects(&other, &file).unwrap(), 0, "the same project isn't added twice");
        let imported = &other.projects().unwrap()[0];
        assert!(imported.logins.is_empty() && imported.notes.contains("Needs a test login for: password"));
        assert!(import_projects(&other, "{}").is_err());
    }
}
