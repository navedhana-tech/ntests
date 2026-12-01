//! Test plans: agents run one after another on a project, like "learn the site, then check accessibility", started by
//! hand, from the CLI, or on a schedule. A plan's runs share one group, so the run page shows them as lanes.
//!
//! Schedules run while the desktop app (also from the tray) or `ntests serve` is open; a time missed while it was
//! closed runs once when it opens again the same day. For runs with nothing open, call `ntests plan run` from cron or
//! CI.

use crate::models::{Run, RunOptions};
use crate::runner::{self, Listener, Update};
use crate::store::{Store, new_id, now};
use crate::{Error, Result};
use chrono::{DateTime, Datelike, Duration, Local, NaiveTime, TimeZone, Weekday};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, mpsc};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Plan {
    #[serde(default)]
    pub id: String,
    pub project_id: String,
    pub name: String,
    /// Each step is one agent's run, with its options, in the order they run
    pub steps: Vec<RunOptions>,
    /// Empty, "hourly", "daily HH:MM" or "weekdays HH:MM", in local time
    #[serde(default)]
    pub schedule: String,
    /// Don't run the next steps when one fails
    #[serde(default = "yes")]
    pub stop_on_failure: bool,
    #[serde(default)]
    pub last_started_at: Option<String>,
    #[serde(default)]
    pub created_at: String,
    /// Running in this process now; filled in when listed
    #[serde(default, skip_deserializing)]
    pub running: bool,
}

fn yes() -> bool {
    true
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Schedule {
    Hourly,
    Daily(NaiveTime),
    Weekdays(NaiveTime),
}

fn parse_schedule(text: &str) -> Result<Option<Schedule>> {
    let text = text.trim();
    if text.is_empty() {
        return Ok(None);
    }
    if text == "hourly" {
        return Ok(Some(Schedule::Hourly));
    }
    let bad = || Error::invalid(format!("A schedule is hourly, daily HH:MM or weekdays HH:MM, not \"{text}\"."));
    let (kind, time) = text.split_once(' ').ok_or_else(bad)?;
    let time = NaiveTime::parse_from_str(time.trim(), "%H:%M").map_err(|_| bad())?;
    match kind {
        "daily" => Ok(Some(Schedule::Daily(time))),
        "weekdays" => Ok(Some(Schedule::Weekdays(time))),
        _ => Err(bad()),
    }
}

/// Whether a scheduled plan should start now: its latest time slot has passed and it hasn't started since. A plan
/// that never ran counts from when it was made, so a new plan waits for its first slot.
fn due(schedule: Schedule, last: DateTime<Local>, now: DateTime<Local>) -> bool {
    match schedule {
        Schedule::Hourly => now - last >= Duration::minutes(59),
        Schedule::Daily(at) | Schedule::Weekdays(at) => {
            if matches!(schedule, Schedule::Weekdays(_)) && matches!(now.weekday(), Weekday::Sat | Weekday::Sun) {
                return false;
            }
            let Some(slot) = Local.from_local_datetime(&now.date_naive().and_time(at)).earliest() else { return false };
            now >= slot && last < slot
        }
    }
}

pub fn check(plan: &Plan) -> Result<()> {
    if plan.name.trim().is_empty() {
        return Err(Error::invalid("Give the plan a name."));
    }
    if plan.steps.is_empty() || plan.steps.len() > 10 {
        return Err(Error::invalid("A plan has 1 to 10 steps."));
    }
    parse_schedule(&plan.schedule)?;
    Ok(())
}

/// Saves a new plan or changes one, and returns it as stored.
pub fn save(store: &Store, mut plan: Plan) -> Result<Plan> {
    check(&plan)?;
    store.project(&plan.project_id)?;
    plan.schedule = plan.schedule.trim().to_string();
    if plan.id.is_empty() {
        plan.id = new_id("pl");
        plan.created_at = now();
    } else {
        let before = store.plan(&plan.id)?;
        (plan.created_at, plan.project_id) = (before.created_at, before.project_id);
    }
    store.save_plan(&plan)?;
    store.plan(&plan.id)
}

/// Plans this process is running, so one isn't started twice at once.
static RUNNING: Mutex<Vec<String>> = Mutex::new(Vec::new());

pub fn is_running(plan_id: &str) -> bool {
    RUNNING.lock().map(|r| r.iter().any(|id| id == plan_id)).unwrap_or(false)
}

fn step_options(plan: &Plan, n: usize, group_id: &str) -> RunOptions {
    RunOptions { group_id: group_id.into(), plan_id: plan.id.clone(), ..plan.steps[n].clone() }
}

/// Starts a plan's first step and returns its run; the next steps start one by one as each ends. The listener hears
/// every step's lines and ends, then `PlanEnded`.
pub fn start(store: &Store, db_path: &Path, plan: &Plan, listener: Listener) -> Result<Run> {
    check(plan)?;
    {
        let mut running = RUNNING.lock().map_err(|_| Error::invalid("Plans are busy"))?;
        if running.contains(&plan.id) {
            return Err(Error::conflict(format!("{} is already running.", plan.name)));
        }
        running.push(plan.id.clone());
    }
    let done = |plan_id: &str| {
        if let Ok(mut running) = RUNNING.lock() {
            running.retain(|id| id != plan_id);
        }
    };
    let project = match store.project(&plan.project_id) {
        Ok(p) => p,
        Err(e) => {
            done(&plan.id);
            return Err(e);
        }
    };
    let (ended, endings) = mpsc::channel::<Run>();
    let outer = listener.clone();
    let follow: Listener = Arc::new(move |update: Update| {
        if let Update::Ended { run } = &update {
            let _ = ended.send(run.clone());
        }
        outer(update);
    });
    let first = match runner::start(store, db_path, &project, &step_options(plan, 0, ""), follow.clone()) {
        Ok(run) => run,
        Err(e) => {
            done(&plan.id);
            return Err(e);
        }
    };
    store.set_plan_started(&plan.id, &now())?;

    let (plan, db_path, group_id) = (plan.clone(), PathBuf::from(db_path), first.group_id.clone());
    let mut current = first.id.clone();
    std::thread::spawn(move || {
        let mut results: Vec<String> = vec![];
        let mut ok = true;
        let mut step = 0;
        while let Ok(run) = endings.recv() {
            if run.id != current {
                continue;
            }
            results.push(format!("{}: {}", run.agent_id, if run.summary.is_empty() { &run.status } else { &run.summary }));
            step += 1;
            let failed = run.status != "completed";
            ok &= !failed;
            if run.status == "stopped" || failed && plan.stop_on_failure || step == plan.steps.len() {
                break;
            }
            let started = Store::open(&db_path).and_then(|store| runner::start(&store, &db_path, &project, &step_options(&plan, step, &group_id), follow.clone()));
            match started {
                Ok(next) => current = next.id,
                Err(e) => {
                    ok = false;
                    results.push(format!("step {} didn't start: {}", step + 1, e.message));
                    break;
                }
            }
        }
        let skipped = plan.steps.len().saturating_sub(step);
        let summary = format!("{}{}", results.join("\n"), if skipped > 0 && !ok { format!("\n{skipped} step(s) not run") } else { String::new() });
        if let Ok(store) = Store::open(&db_path) {
            let title = format!("{}: plan {} {}", project.name, plan.name, if ok { "finished" } else { "stopped early" });
            let _ = store.notify(if ok { "pass" } else { "fail" }, &title, &summary, Some(&project.id), Some(&group_id));
        }
        done(&plan.id);
        listener(Update::PlanEnded { plan_id: plan.id.clone(), group_id, ok, summary });
    });
    Ok(first)
}

/// Starts each scheduled plan when its time comes, checking twice a minute, for as long as this process runs.
pub fn run_scheduler(db_path: PathBuf, listener: Listener) {
    std::thread::spawn(move || {
        loop {
            if let Ok(store) = Store::open(&db_path) {
                for plan in store.plans(None).unwrap_or_default() {
                    let Ok(Some(schedule)) = parse_schedule(&plan.schedule) else { continue };
                    let last = plan.last_started_at.as_deref().unwrap_or(&plan.created_at);
                    let Ok(last) = DateTime::parse_from_rfc3339(last) else { continue };
                    if is_running(&plan.id) || !due(schedule, last.with_timezone(&Local), Local::now()) {
                        continue;
                    }
                    if let Err(e) = start(&store, &db_path, &plan, listener.clone()) {
                        // Counted as started, so a plan that can't start isn't retried every 30 seconds
                        let _ = store.set_plan_started(&plan.id, &now());
                        let _ = store.notify("fail", &format!("Plan {} didn't start on schedule", plan.name), &e.message, Some(&plan.project_id), None);
                    }
                }
            }
            std::thread::sleep(std::time::Duration::from_secs(30));
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(text: &str) -> DateTime<Local> {
        Local.from_local_datetime(&chrono::NaiveDateTime::parse_from_str(text, "%Y-%m-%d %H:%M").unwrap()).unwrap()
    }

    #[test]
    fn schedules_are_read_and_come_due_once_per_slot() {
        assert_eq!(parse_schedule("").unwrap(), None);
        assert!(parse_schedule("daily 25:00").is_err() && parse_schedule("monthly 02:00").is_err() && parse_schedule("daily").is_err());
        let daily = parse_schedule("daily 02:00").unwrap().unwrap();
        // 2026-11-04 is a Wednesday
        assert!(due(daily, at("2026-11-03 02:05"), at("2026-11-04 02:00")), "today's slot passed, last run was yesterday");
        assert!(!due(daily, at("2026-11-04 02:00"), at("2026-11-04 09:00")), "already ran today");
        assert!(!due(daily, at("2026-11-03 10:00"), at("2026-11-04 01:59")), "today's slot hasn't come");
        assert!(due(daily, at("2026-11-01 10:00"), at("2026-11-04 09:00")), "a missed slot runs once when the app opens that day");
        let weekdays = parse_schedule("weekdays 02:00").unwrap().unwrap();
        assert!(!due(weekdays, at("2026-11-06 02:00"), at("2026-11-07 03:00")), "not on a Saturday");
        assert!(due(weekdays, at("2026-11-06 02:00"), at("2026-11-09 03:00")), "Monday");
        let hourly = parse_schedule("hourly").unwrap().unwrap();
        assert!(!due(hourly, at("2026-11-04 09:30"), at("2026-11-04 10:00")) && due(hourly, at("2026-11-04 09:00"), at("2026-11-04 10:00")));
    }

    #[test]
    fn a_plan_needs_a_name_and_steps() {
        let plan = Plan {
            id: String::new(),
            project_id: "p".into(),
            name: "Nightly".into(),
            steps: vec![RunOptions::default()],
            schedule: "daily 02:00".into(),
            stop_on_failure: true,
            last_started_at: None,
            created_at: String::new(),
            running: false,
        };
        assert!(check(&plan).is_ok());
        assert!(check(&Plan { name: " ".into(), ..plan.clone() }).is_err());
        assert!(check(&Plan { steps: vec![], ..plan.clone() }).is_err());
        assert!(check(&Plan { schedule: "sometimes".into(), ..plan }).is_err());
    }
}
