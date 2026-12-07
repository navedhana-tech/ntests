//! app.db: what the app manages itself. Projects, runs, findings triage and settings. What the agents learned stays
//! in each site's own database and is only read (see knowledge.rs).

use crate::models::*;
use crate::plans::Plan;
use crate::{Error, Result};
use rusqlite::{Connection, OptionalExtension, Row, params};
use std::path::Path;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, environment TEXT NOT NULL, allow_forms INTEGER NOT NULL,
    field_values TEXT NOT NULL DEFAULT '{}', logins TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, visits INTEGER, actions INTEGER, headless INTEGER,
    allow_forms INTEGER, vision INTEGER, started_at TEXT, ended_at TEXT, exit_code INTEGER, pid INTEGER, log_path TEXT, summary TEXT DEFAULT '',
    agent_id TEXT NOT NULL DEFAULT 'learning', group_id TEXT NOT NULL DEFAULT '', plan_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, name TEXT NOT NULL, steps TEXT NOT NULL, schedule TEXT NOT NULL DEFAULT '',
    stop_on_failure INTEGER NOT NULL DEFAULT 1, last_started_at TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS triage (
    project_id TEXT, finding TEXT, status TEXT, note TEXT DEFAULT '', updated_at TEXT, PRIMARY KEY (project_id, finding)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, tone TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
    project_id TEXT, run_id TEXT, read INTEGER NOT NULL DEFAULT 0
);
";

/// Something the user should hear about, like a run that ended or a regression, kept until read or cleared.
#[derive(Debug, Clone, serde::Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Notification {
    pub id: i64,
    pub at: String,
    /// pass, fail or info
    pub tone: String,
    pub title: String,
    pub body: String,
    pub project_id: Option<String>,
    pub run_id: Option<String>,
    pub read: bool,
}

pub struct Store {
    pub db: Connection,
}

pub fn now() -> String {
    chrono::Local::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, false)
}

/// A short id that sorts by creation time.
pub fn new_id(prefix: &str) -> String {
    use std::sync::atomic::{AtomicU32, Ordering};
    static COUNTER: AtomicU32 = AtomicU32::new(0);
    let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_millis();
    format!("{prefix}{nanos:x}{:02x}", COUNTER.fetch_add(1, Ordering::Relaxed) % 256)
}

fn project_from(row: &Row) -> rusqlite::Result<Project> {
    Ok(Project {
        id: row.get("id")?,
        name: row.get("name")?,
        url: row.get("url")?,
        environment: row.get("environment")?,
        allow_forms: row.get::<_, i64>("allow_forms")? != 0,
        field_values: serde_json::from_str(&row.get::<_, String>("field_values")?).unwrap_or_default(),
        logins: serde_json::from_str(&row.get::<_, String>("logins")?).unwrap_or_default(),
        notes: row.get("notes")?,
        created_at: row.get("created_at")?,
    })
}

fn run_from(row: &Row) -> rusqlite::Result<Run> {
    Ok(Run {
        id: row.get("id")?,
        project_id: row.get("project_id")?,
        agent_id: row.get("agent_id")?,
        group_id: row.get("group_id")?,
        plan_id: row.get("plan_id")?,
        status: row.get("status")?,
        visits: row.get("visits")?,
        actions: row.get("actions")?,
        headless: row.get::<_, i64>("headless")? != 0,
        allow_forms: row.get::<_, i64>("allow_forms")? != 0,
        vision: row.get::<_, i64>("vision")? != 0,
        started_at: row.get("started_at")?,
        ended_at: row.get("ended_at")?,
        exit_code: row.get("exit_code")?,
        pid: row.get("pid")?,
        log_path: row.get("log_path")?,
        summary: row.get::<_, Option<String>>("summary")?.unwrap_or_default(),
    })
}

fn plan_from(row: &Row) -> rusqlite::Result<Plan> {
    Ok(Plan {
        id: row.get("id")?,
        project_id: row.get("project_id")?,
        name: row.get("name")?,
        steps: serde_json::from_str(&row.get::<_, String>("steps")?).unwrap_or_default(),
        schedule: row.get("schedule")?,
        stop_on_failure: row.get::<_, i64>("stop_on_failure")? != 0,
        last_started_at: row.get("last_started_at")?,
        created_at: row.get("created_at")?,
        running: false,
    })
}

fn check_input(input: &ProjectInput) -> Result<()> {
    if input.name.trim().is_empty() {
        return Err(Error::invalid("Give the project a name."));
    }
    if !(input.url.starts_with("http://") || input.url.starts_with("https://")) || crate::paths::host_of(&input.url).is_none() {
        return Err(Error::invalid("The URL must be absolute, like https://staging.example.com/"));
    }
    if !["local", "staging", "production"].contains(&input.environment.as_str()) {
        return Err(Error::invalid("Environment must be local, staging or production."));
    }
    Ok(())
}

impl Store {
    pub fn open(path: &Path) -> Result<Store> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let db = Connection::open(path)?;
        db.pragma_update(None, "journal_mode", "WAL")?;
        db.busy_timeout(std::time::Duration::from_secs(5))?;
        db.execute_batch(SCHEMA)?;
        // Columns added after the first release; an app.db made before gets them here
        for column in ["agent_id TEXT NOT NULL DEFAULT 'learning'", "group_id TEXT NOT NULL DEFAULT ''", "plan_id TEXT NOT NULL DEFAULT ''"] {
            match db.execute(&format!("ALTER TABLE runs ADD COLUMN {column}"), []) {
                Err(e) if !e.to_string().contains("duplicate column") => return Err(e.into()),
                _ => {}
            }
        }
        match db.execute("ALTER TABLE triage ADD COLUMN visit INTEGER NOT NULL DEFAULT 0", []) {
            Err(e) if !e.to_string().contains("duplicate column") => return Err(e.into()),
            _ => {}
        }
        Ok(Store { db })
    }

    pub fn open_default() -> Result<Store> {
        Store::open(&crate::paths::app_db())
    }

    // --- projects -------------------------------------------------------------------------------------------------

    pub fn projects(&self) -> Result<Vec<Project>> {
        let mut statement = self.db.prepare("SELECT * FROM projects ORDER BY created_at DESC")?;
        let rows = statement.query_map([], project_from)?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    pub fn project(&self, id: &str) -> Result<Project> {
        self.db
            .query_row("SELECT * FROM projects WHERE id = ?1", [id], project_from)
            .optional()?
            .ok_or_else(|| Error::not_found(format!("No project {id}")))
    }

    /// By id, or by name ignoring case, for the CLI.
    pub fn find_project(&self, id_or_name: &str) -> Result<Project> {
        self.project(id_or_name).or_else(|_| {
            self.projects()?
                .into_iter()
                .find(|p| p.name.eq_ignore_ascii_case(id_or_name))
                .ok_or_else(|| Error::not_found(format!("No project named {id_or_name}")))
        })
    }

    pub fn create_project(&self, input: &ProjectInput) -> Result<Project> {
        check_input(input)?;
        let project = Project {
            id: new_id("p"),
            name: input.name.trim().into(),
            url: input.url.trim().into(),
            environment: input.environment.clone(),
            allow_forms: input.allow_forms,
            field_values: input.field_values.clone(),
            logins: vec![],
            notes: input.notes.clone(),
            created_at: now(),
        };
        self.db.execute(
            "INSERT INTO projects VALUES (?1, ?2, ?3, ?4, ?5, ?6, '[]', ?7, ?8)",
            params![project.id, project.name, project.url, project.environment, project.allow_forms as i64,
                    serde_json::to_string(&project.field_values)?, project.notes, project.created_at],
        )?;
        Ok(project)
    }

    pub fn update_project(&self, id: &str, input: &ProjectInput) -> Result<Project> {
        check_input(input)?;
        let changed = self.db.execute(
            "UPDATE projects SET name = ?2, url = ?3, environment = ?4, allow_forms = ?5, field_values = ?6, notes = ?7 WHERE id = ?1",
            params![id, input.name.trim(), input.url.trim(), input.environment, input.allow_forms as i64,
                    serde_json::to_string(&input.field_values)?, input.notes],
        )?;
        if changed == 0 {
            return Err(Error::not_found(format!("No project {id}")));
        }
        self.project(id)
    }

    pub fn set_logins(&self, id: &str, logins: &[String]) -> Result<()> {
        self.db.execute("UPDATE projects SET logins = ?2 WHERE id = ?1", params![id, serde_json::to_string(logins)?])?;
        Ok(())
    }

    pub fn delete_project(&self, id: &str) -> Result<()> {
        self.db.execute("DELETE FROM runs WHERE project_id = ?1", [id])?;
        self.db.execute("DELETE FROM plans WHERE project_id = ?1", [id])?;
        self.db.execute("DELETE FROM triage WHERE project_id = ?1", [id])?;
        self.db.execute("DELETE FROM projects WHERE id = ?1", [id])?;
        Ok(())
    }

    // --- runs -----------------------------------------------------------------------------------------------------

    pub fn insert_run(&self, run: &Run) -> Result<()> {
        self.db.execute(
            "INSERT INTO runs (id, project_id, status, visits, actions, headless, allow_forms, vision, started_at, ended_at, exit_code, pid,
                log_path, summary, agent_id, group_id, plan_id) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, ?17)",
            params![run.id, run.project_id, run.status, run.visits, run.actions, run.headless as i64, run.allow_forms as i64,
                    run.vision as i64, run.started_at, run.ended_at, run.exit_code, run.pid, run.log_path, run.summary,
                    run.agent_id, run.group_id, run.plan_id],
        )?;
        Ok(())
    }

    pub fn set_run_pid(&self, id: &str, pid: u32) -> Result<()> {
        self.db.execute("UPDATE runs SET pid = ?2 WHERE id = ?1", params![id, pid])?;
        Ok(())
    }

    /// Ends a run once. A run already ended, like one the user stopped, keeps its status.
    pub fn finish_run(&self, id: &str, status: &str, exit_code: Option<i32>, summary: &str) -> Result<()> {
        self.db.execute(
            "UPDATE runs SET status = ?2, exit_code = ?3, summary = ?4, ended_at = ?5 WHERE id = ?1 AND status = 'running'",
            params![id, status, exit_code, summary, now()],
        )?;
        Ok(())
    }

    pub fn run(&self, id: &str) -> Result<Run> {
        self.db
            .query_row("SELECT * FROM runs WHERE id = ?1", [id], run_from)
            .optional()?
            .ok_or_else(|| Error::not_found(format!("No run {id}")))
    }

    pub fn runs(&self, project_id: Option<&str>, limit: u32) -> Result<Vec<Run>> {
        let mut statement = self.db.prepare(
            "SELECT * FROM runs WHERE (?1 IS NULL OR project_id = ?1) ORDER BY started_at DESC, id DESC LIMIT ?2",
        )?;
        let rows = statement.query_map(params![project_id, limit], run_from)?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    /// Runs started together, in the order they started.
    pub fn group(&self, group_id: &str) -> Result<Vec<Run>> {
        let mut statement = self.db.prepare("SELECT * FROM runs WHERE group_id = ?1 AND group_id != '' ORDER BY started_at, id")?;
        let rows = statement.query_map([group_id], run_from)?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    pub fn running(&self) -> Result<Vec<Run>> {
        let mut statement = self.db.prepare("SELECT * FROM runs WHERE status = 'running'")?;
        let rows = statement.query_map([], run_from)?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    // --- plans ----------------------------------------------------------------------------------------------------

    pub fn plans(&self, project_id: Option<&str>) -> Result<Vec<Plan>> {
        let mut statement = self.db.prepare("SELECT * FROM plans WHERE (?1 IS NULL OR project_id = ?1) ORDER BY created_at")?;
        let rows = statement.query_map([project_id], plan_from)?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    pub fn plan(&self, id: &str) -> Result<Plan> {
        self.db
            .query_row("SELECT * FROM plans WHERE id = ?1", [id], plan_from)
            .optional()?
            .ok_or_else(|| Error::not_found(format!("No plan {id}")))
    }

    /// Adds the plan, or replaces the one with its id. When it last started is kept by the app, not by an edit.
    pub fn save_plan(&self, plan: &Plan) -> Result<()> {
        self.db.execute(
            "INSERT INTO plans (id, project_id, name, steps, schedule, stop_on_failure, created_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
             ON CONFLICT DO UPDATE SET name = excluded.name, steps = excluded.steps, schedule = excluded.schedule, stop_on_failure = excluded.stop_on_failure",
            params![plan.id, plan.project_id, plan.name, serde_json::to_string(&plan.steps)?, plan.schedule, plan.stop_on_failure as i64, plan.created_at],
        )?;
        Ok(())
    }

    pub fn delete_plan(&self, id: &str) -> Result<()> {
        self.db.execute("DELETE FROM plans WHERE id = ?1", [id])?;
        Ok(())
    }

    pub fn set_plan_started(&self, id: &str, at: &str) -> Result<()> {
        self.db.execute("UPDATE plans SET last_started_at = ?2 WHERE id = ?1", params![id, at])?;
        Ok(())
    }

    // --- triage ---------------------------------------------------------------------------------------------------

    /// Each triaged finding: its status, note, and the last visit it had been seen on when triaged
    pub fn triage(&self, project_id: &str) -> Result<std::collections::HashMap<String, (String, String, i64)>> {
        let mut statement = self.db.prepare("SELECT finding, status, note, visit FROM triage WHERE project_id = ?1")?;
        let rows = statement.query_map([project_id], |r| Ok((r.get::<_, String>(0)?, (r.get(1)?, r.get(2)?, r.get(3)?))))?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    pub fn set_triage(&self, project_id: &str, finding: &str, status: &str, note: &str, visit: i64) -> Result<()> {
        if !["open", "not_a_bug", "fixed"].contains(&status) {
            return Err(Error::invalid("Status must be open, not_a_bug or fixed."));
        }
        self.db.execute(
            "INSERT INTO triage (project_id, finding, status, note, updated_at, visit) VALUES (?1, ?2, ?3, ?4, ?5, ?6)
             ON CONFLICT DO UPDATE SET status = excluded.status, note = excluded.note, updated_at = excluded.updated_at, visit = excluded.visit",
            params![project_id, finding, status, note, now(), visit],
        )?;
        Ok(())
    }

    // --- notifications --------------------------------------------------------------------------------------------

    pub fn notify(&self, tone: &str, title: &str, body: &str, project_id: Option<&str>, run_id: Option<&str>) -> Result<Notification> {
        self.db.execute(
            "INSERT INTO notifications (at, tone, title, body, project_id, run_id) VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![now(), tone, title, body, project_id, run_id],
        )?;
        // Only the latest few hundred are kept: this is a list of what happened lately, not an archive
        self.db.execute("DELETE FROM notifications WHERE id <= (SELECT MAX(id) - 300 FROM notifications)", [])?;
        let id = self.db.last_insert_rowid();
        Ok(self.notifications(1)?.into_iter().find(|n| n.id == id).unwrap())
    }

    pub fn notifications(&self, limit: u32) -> Result<Vec<Notification>> {
        let mut statement = self.db.prepare("SELECT * FROM notifications ORDER BY id DESC LIMIT ?1")?;
        let rows = statement.query_map([limit], |r| {
            Ok(Notification {
                id: r.get("id")?,
                at: r.get("at")?,
                tone: r.get("tone")?,
                title: r.get("title")?,
                body: r.get("body")?,
                project_id: r.get("project_id")?,
                run_id: r.get("run_id")?,
                read: r.get::<_, i64>("read")? != 0,
            })
        })?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    pub fn mark_notifications_read(&self) -> Result<()> {
        self.db.execute("UPDATE notifications SET read = 1 WHERE read = 0", [])?;
        Ok(())
    }

    pub fn clear_notifications(&self) -> Result<()> {
        self.db.execute("DELETE FROM notifications", [])?;
        Ok(())
    }

    // --- settings -------------------------------------------------------------------------------------------------

    pub fn settings(&self) -> Result<Settings> {
        let stored: Option<String> = self.db.query_row("SELECT value FROM settings WHERE key = 'settings'", [], |r| r.get(0)).optional()?;
        // Fields added later keep their defaults
        let mut value = serde_json::to_value(Settings::default())?;
        if let Some(Ok(serde_json::Value::Object(saved))) = stored.map(|s| serde_json::from_str::<serde_json::Value>(&s)) {
            for (key, v) in saved {
                value[key] = v;
            }
        }
        Ok(serde_json::from_value(value)?)
    }

    pub fn save_settings(&self, settings: &Settings) -> Result<()> {
        self.db.execute(
            "INSERT INTO settings VALUES ('settings', ?1) ON CONFLICT DO UPDATE SET value = excluded.value",
            [serde_json::to_string(settings)?],
        )?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn input(name: &str, url: &str) -> ProjectInput {
        ProjectInput { name: name.into(), url: url.into(), environment: "staging".into(), ..Default::default() }
    }

    #[test]
    fn an_app_db_from_before_agents_keeps_its_runs_as_the_learners() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("app.db");
        Connection::open(&path)
            .unwrap()
            .execute_batch(
                "CREATE TABLE runs (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, visits INTEGER, actions INTEGER, headless INTEGER,
                 allow_forms INTEGER, vision INTEGER, started_at TEXT, ended_at TEXT, exit_code INTEGER, pid INTEGER, log_path TEXT, summary TEXT DEFAULT '');
                 INSERT INTO runs VALUES ('r1', 'p1', 'completed', 2, 40, 0, 0, 0, '2026-11-01', NULL, 0, NULL, 'r1.log', 'done');",
            )
            .unwrap();
        let store = Store::open(&path).unwrap();
        let run = store.run("r1").unwrap();
        assert_eq!((run.agent_id.as_str(), run.summary.as_str()), ("learning", "done"));
        assert!(Store::open(&path).is_ok(), "opening it again doesn't add the columns twice");
    }

    #[test]
    fn projects_runs_triage_and_settings_round_trip() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(&dir.path().join("app.db")).unwrap();
        assert!(store.create_project(&input("", "https://x.test/")).is_err(), "a name is needed");
        assert!(store.create_project(&input("Shop", "x.test")).is_err(), "the URL must be absolute");
        let shop = store.create_project(&input("Shop", "https://x.test/")).unwrap();
        assert_eq!(store.find_project("shop").unwrap().id, shop.id);

        let run = Run {
            id: new_id("r"), project_id: shop.id.clone(), agent_id: "learning".into(), group_id: "g".into(), plan_id: String::new(), status: "running".into(), visits: 2, actions: 40, headless: true,
            allow_forms: false, vision: false, started_at: now(), ended_at: None, exit_code: None, pid: None, log_path: "x.log".into(),
            summary: String::new(),
        };
        store.insert_run(&run).unwrap();
        store.finish_run(&run.id, "stopped", None, "Stopped by you").unwrap();
        store.finish_run(&run.id, "failed", Some(1), "ignored").unwrap();
        assert_eq!(store.run(&run.id).unwrap().status, "stopped", "an ended run keeps how it ended");

        store.set_triage(&shop.id, "f1", "not_a_bug", "by design", 3).unwrap();
        assert_eq!(store.triage(&shop.id).unwrap()["f1"], ("not_a_bug".into(), "by design".into(), 3));
        assert!(store.set_triage(&shop.id, "f1", "maybe", "", 0).is_err());

        let mut settings = store.settings().unwrap();
        settings.default_visits = 3;
        store.save_settings(&settings).unwrap();
        assert_eq!(store.settings().unwrap().default_visits, 3);

        store.delete_project(&shop.id).unwrap();
        assert!(store.projects().unwrap().is_empty() && store.runs(None, 10).unwrap().is_empty());
    }
}
