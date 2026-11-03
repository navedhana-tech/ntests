//! What the agent learned about a site, read from its `site_memory.db`. Opened read-only, and every query is
//! forgiving: the agents are under development, so a table or column that doesn't exist yet reads as empty.

use crate::models::Project;
use crate::{Error, Result, paths};
use rusqlite::{Connection, OpenFlags, Params, Row};
use serde::Serialize;
use serde_json::Value;
use std::collections::HashMap;

pub struct Site {
    db: Connection,
    website: String,
}

#[derive(Debug, Clone, Serialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct Overview {
    pub purpose: String,
    pub journeys: Vec<String>,
    pub rules: Vec<String>,
    pub questions: Vec<String>,
    pub beliefs: Vec<String>,
    pub visits: u32,
    pub pages: u32,
    pub flows_worked: u32,
    pub flows_broken: u32,
    pub flows_unclear: u32,
    pub flows_untried: u32,
    pub needs_login: u32,
    pub controls_known: u32,
    pub test_accounts: u32,
    pub last_visit: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Page {
    pub page: String,
    pub purpose: String,
    pub support: i64,
    pub doubts: i64,
    pub flows: u32,
    pub first_seen: Option<i64>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Flow {
    pub id: String,
    pub page: String,
    pub goal: String,
    pub importance: i64,
    /// normal uses a feature properly, negative breaks one thing on purpose
    pub intent: String,
    pub verdict: String,
    pub status: String,
    pub last_result: String,
    pub times_done: i64,
    pub last_run: i64,
    pub steps: Vec<String>,
    pub requires: Vec<String>,
    pub produces: Vec<String>,
    /// Its verdict on each visit that ran it, oldest first: the last result of that visit
    pub history: Vec<(i64, String)>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Journey {
    pub goal: String,
    pub steps: Vec<String>,
    pub verdict: String,
    pub failed_at: String,
    pub times_run: i64,
    pub last_run: i64,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FieldRule {
    pub field: String,
    pub rule: String,
    pub value: String,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Observation {
    pub id: i64,
    pub run: i64,
    pub goal: String,
    pub intent: String,
    pub page: String,
    pub went_to: String,
    pub reply: Vec<String>,
    pub tone: String,
    pub calls: Vec<String>,
    pub verdict: String,
    pub explanation: String,
    pub belief: String,
    /// Names of the fields filled; the values stay in the site's memory
    pub fields: Vec<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct VisitStats {
    pub run: i64,
    pub started: String,
    pub ended: String,
    pub actions: i64,
    pub new_relationships: i64,
    pub surprises: i64,
    pub llm_calls: i64,
    pub llm_seconds: f64,
    pub llm_tokens: i64,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DataFlow {
    pub field: String,
    pub from_page: String,
    pub to_page: String,
    pub seen: i64,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DataCheck {
    pub flow: String,
    pub kind: String,
    pub passed: bool,
    pub detail: String,
    pub run: i64,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Surprise {
    pub run: i64,
    pub component: String,
    pub expected: String,
    pub actual: String,
}

fn list(text: Option<String>) -> Vec<String> {
    match text.and_then(|t| serde_json::from_str::<Value>(&t).ok()) {
        Some(Value::Array(items)) => items.into_iter().map(|v| v.as_str().map(String::from).unwrap_or_else(|| v.to_string())).collect(),
        _ => vec![],
    }
}

/// A flow whose result changed between two visits: it broke, or it was fixed.
#[derive(Debug, Clone, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Change {
    pub flow_id: String,
    pub goal: String,
    pub page: String,
    pub intent: String,
    /// broke or fixed
    pub kind: String,
    pub before_visit: i64,
    pub after_visit: i64,
}

/// Changes from per-visit verdicts, given as (flow, visit, verdict) in the order they were seen. A visit's verdict for a
/// flow is the last one in it; unclear results say nothing either way, so they are skipped.
pub fn changes_from(observed: &[(String, i64, String)]) -> Vec<(String, String, i64, i64)> {
    let mut by_flow: Vec<(String, Vec<(i64, String)>)> = vec![];
    for (flow, visit, verdict) in observed {
        if verdict != "worked" && verdict != "did_not_work" {
            continue;
        }
        let entry = match by_flow.iter_mut().position(|(f, _)| f == flow) {
            Some(n) => &mut by_flow[n].1,
            None => {
                by_flow.push((flow.clone(), vec![]));
                &mut by_flow.last_mut().unwrap().1
            }
        };
        match entry.last_mut() {
            Some((v, last)) if v == visit => *last = verdict.clone(),
            _ => entry.push((*visit, verdict.clone())),
        }
    }
    by_flow
        .into_iter()
        .filter_map(|(flow, visits)| {
            let [.., (before_visit, before), (after_visit, after)] = visits.as_slice() else { return None };
            (before != after).then(|| (flow, if after == "worked" { "fixed" } else { "broke" }.to_string(), *before_visit, *after_visit))
        })
        .collect()
}

impl Site {
    /// The memory of a project's site, or None if the agent hasn't visited it yet.
    pub fn open(project: &Project) -> Result<Option<Site>> {
        let website = paths::host_of(&project.url).ok_or_else(|| Error::invalid("The project's URL has no host."))?;
        let path = paths::site_dir(&project.url).unwrap().join("site_memory.db");
        if !path.is_file() {
            return Ok(None);
        }
        let db = Connection::open_with_flags(&path, OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
        db.busy_timeout(std::time::Duration::from_secs(5))?;
        Ok(Some(Site { db, website }))
    }

    fn rows<T>(&self, sql: &str, params: impl Params, map: impl FnMut(&Row) -> rusqlite::Result<T>) -> Vec<T> {
        let Ok(mut statement) = self.db.prepare(sql) else { return vec![] };
        statement.query_map(params, map).map(|rows| rows.filter_map(|r| r.ok()).collect()).unwrap_or_default()
    }

    fn count(&self, sql: &str) -> u32 {
        self.db.query_row(sql, [&self.website], |r| r.get::<_, i64>(0)).map(|n| n as u32).unwrap_or(0)
    }

    pub fn goals(&self) -> HashMap<String, String> {
        self.rows("SELECT id, goal FROM learned_flows WHERE website = ?1", [&self.website], |r| Ok((r.get(0)?, r.get(1)?))).into_iter().collect()
    }

    fn component_names(&self) -> HashMap<String, String> {
        self.rows("SELECT id, name FROM nodes WHERE website = ?1 AND type = 'component'", [&self.website], |r| Ok((r.get(0)?, r.get(1)?)))
            .into_iter()
            .collect()
    }

    pub fn overview(&self) -> Overview {
        let mut overview = self
            .rows("SELECT purpose, journeys, rules, questions FROM site_overview WHERE website = ?1", [&self.website], |r| {
                Ok(Overview {
                    purpose: r.get::<_, Option<String>>(0)?.unwrap_or_default(),
                    journeys: list(r.get(1)?),
                    rules: list(r.get(2)?),
                    questions: list(r.get(3)?),
                    ..Default::default()
                })
            })
            .pop()
            .unwrap_or_default();
        let w = "website = ?1";
        overview.visits = self.count(&format!("SELECT COUNT(*) FROM runs WHERE {w} AND ended IS NOT NULL"));
        overview.pages = self.count(&format!("SELECT COUNT(*) FROM page_meanings WHERE {w} AND purpose != ''"));
        overview.flows_worked = self.count(&format!("SELECT COUNT(*) FROM learned_flows WHERE {w} AND verdict = 'worked'"));
        overview.flows_broken = self.count(&format!("SELECT COUNT(*) FROM learned_flows WHERE {w} AND verdict = 'did_not_work'"));
        overview.flows_unclear = self.count(&format!("SELECT COUNT(*) FROM learned_flows WHERE {w} AND verdict = 'unclear'"));
        overview.flows_untried = self.count(&format!("SELECT COUNT(*) FROM learned_flows WHERE {w} AND times_done = 0 AND status = 'todo'"));
        overview.needs_login = self.count(&format!("SELECT COUNT(*) FROM learned_flows WHERE {w} AND status = 'needs_login'"));
        overview.controls_known = self.count(&format!("SELECT COUNT(*) FROM nodes WHERE {w} AND type = 'component'"));
        overview.test_accounts = self.count(&format!("SELECT COUNT(*) FROM test_identities WHERE {w}"));
        overview.last_visit = self.rows("SELECT MAX(ended) FROM runs WHERE website = ?1", [&self.website], |r| r.get::<_, Option<String>>(0)).pop().flatten();
        let mut beliefs: Vec<String> = vec![];
        for belief in self.rows("SELECT belief FROM observations WHERE website = ?1 AND belief != '' ORDER BY id DESC", [&self.website], |r| r.get::<_, String>(0)) {
            if !beliefs.contains(&belief) && beliefs.len() < 12 {
                beliefs.push(belief);
            }
        }
        overview.beliefs = beliefs;
        overview
    }

    pub fn pages(&self) -> Vec<Page> {
        let flows: HashMap<String, u32> =
            self.rows("SELECT page, COUNT(*) FROM learned_flows WHERE website = ?1 GROUP BY page", [&self.website], |r| Ok((r.get(0)?, r.get(1)?))).into_iter().collect();
        let mut pages = self.rows(
            "SELECT page, purpose, support, doubts, run FROM page_meanings WHERE website = ?1 ORDER BY page",
            [&self.website],
            |r| {
                Ok(Page {
                    page: r.get(0)?,
                    purpose: r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                    support: r.get::<_, Option<i64>>(2)?.unwrap_or(0),
                    doubts: r.get::<_, Option<i64>>(3)?.unwrap_or(0),
                    flows: 0,
                    first_seen: r.get(4)?,
                })
            },
        );
        for page in &mut pages {
            page.flows = flows.get(&page.page).copied().unwrap_or(0);
        }
        pages
    }

    pub fn flows(&self) -> Vec<Flow> {
        let history = self.history();
        let state: HashMap<String, (Vec<String>, Vec<String>)> = self
            .rows("SELECT flow, requires, produces FROM flow_state WHERE website = ?1", [&self.website], |r| Ok((r.get::<_, String>(0)?, (list(r.get(1)?), list(r.get(2)?)))))
            .into_iter()
            .collect();
        self.rows(
            "SELECT id, page, goal, importance, intent, verdict, status, last_result, times_done, last_run, steps FROM learned_flows WHERE website = ?1 ORDER BY importance DESC, page, goal",
            [&self.website],
            |r| {
                let id: String = r.get(0)?;
                let steps = match r.get::<_, Option<String>>(10)?.and_then(|s| serde_json::from_str::<Value>(&s).ok()) {
                    Some(Value::Array(steps)) => steps
                        .iter()
                        .map(|s| {
                            let name = s.get("name").and_then(Value::as_str).unwrap_or("");
                            let action = s.get("action").and_then(Value::as_str).unwrap_or("");
                            if name.is_empty() { action.to_string() } else { name.to_string() }
                        })
                        .collect(),
                    _ => vec![],
                };
                let (requires, produces) = state.get(&id).cloned().unwrap_or_default();
                let history = history.get(&id).cloned().unwrap_or_default();
                Ok(Flow {
                    page: r.get(1)?,
                    goal: r.get(2)?,
                    importance: r.get::<_, Option<i64>>(3)?.unwrap_or(0),
                    intent: r.get::<_, Option<String>>(4)?.unwrap_or_else(|| "normal".into()),
                    verdict: r.get::<_, Option<String>>(5)?.unwrap_or_default(),
                    status: r.get::<_, Option<String>>(6)?.unwrap_or_default(),
                    last_result: r.get::<_, Option<String>>(7)?.unwrap_or_default(),
                    times_done: r.get::<_, Option<i64>>(8)?.unwrap_or(0),
                    last_run: r.get::<_, Option<i64>>(9)?.unwrap_or(0),
                    steps,
                    requires,
                    produces,
                    history,
                    id,
                })
            },
        )
    }

    pub fn journeys(&self) -> Vec<Journey> {
        let goals = self.goals();
        let name = |id: &str| goals.get(id).cloned().unwrap_or_else(|| "a flow no longer known".into());
        self.rows("SELECT goal, steps, verdict, failed_at, times_run, last_run FROM journeys WHERE website = ?1", [&self.website], |r| {
            Ok(Journey {
                goal: r.get(0)?,
                steps: list(r.get(1)?).iter().map(|s| name(s)).collect(),
                verdict: r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                failed_at: r.get::<_, Option<String>>(3)?.filter(|s| !s.is_empty()).map(|s| name(&s)).unwrap_or_default(),
                times_run: r.get::<_, Option<i64>>(4)?.unwrap_or(0),
                last_run: r.get::<_, Option<i64>>(5)?.unwrap_or(0),
            })
        })
    }

    pub fn field_rules(&self) -> Vec<FieldRule> {
        let names = self.component_names();
        self.rows("SELECT field, rule, value FROM field_rules WHERE website = ?1 ORDER BY field", [&self.website], |r| {
            let field: String = r.get(0)?;
            Ok(FieldRule { field: names.get(&field).cloned().unwrap_or(field), rule: r.get(1)?, value: r.get::<_, Option<String>>(2)?.unwrap_or_default() })
        })
    }

    pub fn test_accounts(&self) -> Vec<(String, i64)> {
        self.rows("SELECT email, created_run FROM test_identities WHERE website = ?1 ORDER BY created_run", [&self.website], |r| Ok((r.get(0)?, r.get::<_, Option<i64>>(1)?.unwrap_or(0))))
    }

    pub fn observations(&self, limit: u32, offset: u32) -> Vec<Observation> {
        let names = self.component_names();
        self.rows(
            "SELECT id, run, goal, intent, page, went_to, reply, tone, calls, verdict, explanation, belief, typed FROM observations WHERE website = ?1 ORDER BY id DESC LIMIT ?2 OFFSET ?3",
            rusqlite::params![self.website, limit, offset],
            |r| {
                let fields = match r.get::<_, Option<String>>(12)?.and_then(|t| serde_json::from_str::<Value>(&t).ok()) {
                    Some(Value::Object(typed)) => typed.keys().map(|k| names.get(k).cloned().unwrap_or_else(|| k.clone())).collect(),
                    _ => vec![],
                };
                Ok(Observation {
                    id: r.get(0)?,
                    run: r.get::<_, Option<i64>>(1)?.unwrap_or(0),
                    goal: r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                    intent: r.get::<_, Option<String>>(3)?.unwrap_or_default(),
                    page: r.get::<_, Option<String>>(4)?.unwrap_or_default(),
                    went_to: r.get::<_, Option<String>>(5)?.unwrap_or_default(),
                    reply: list(r.get(6)?),
                    tone: r.get::<_, Option<String>>(7)?.unwrap_or_default(),
                    calls: list(r.get(8)?),
                    verdict: r.get::<_, Option<String>>(9)?.unwrap_or_default(),
                    explanation: r.get::<_, Option<String>>(10)?.unwrap_or_default(),
                    belief: r.get::<_, Option<String>>(11)?.unwrap_or_default(),
                    fields,
                })
            },
        )
    }

    pub fn data_flow(&self) -> Vec<DataFlow> {
        let names = self.component_names();
        self.rows("SELECT field, from_page, to_page, seen FROM data_flow WHERE website = ?1 ORDER BY seen DESC", [&self.website], |r| {
            let field: String = r.get(0)?;
            Ok(DataFlow { field: names.get(&field).cloned().unwrap_or(field), from_page: r.get(1)?, to_page: r.get(2)?, seen: r.get(3)? })
        })
    }

    pub fn data_checks(&self) -> Vec<DataCheck> {
        let goals = self.goals();
        self.rows("SELECT flow, kind, passed, detail, run FROM data_checks WHERE website = ?1", [&self.website], |r| {
            let flow: String = r.get(0)?;
            Ok(DataCheck {
                flow: goals.get(&flow).cloned().unwrap_or(flow),
                kind: r.get(1)?,
                passed: r.get::<_, i64>(2)? != 0,
                detail: r.get::<_, Option<String>>(3)?.unwrap_or_default(),
                run: r.get::<_, Option<i64>>(4)?.unwrap_or(0),
            })
        })
    }

    pub fn surprises(&self) -> Vec<Surprise> {
        let names = self.component_names();
        self.rows("SELECT run, component, expected, actual FROM surprises WHERE website = ?1 ORDER BY run DESC LIMIT 200", [&self.website], |r| {
            let component: String = r.get(1)?;
            Ok(Surprise { run: r.get(0)?, component: names.get(&component).cloned().unwrap_or(component), expected: r.get(2)?, actual: r.get(3)? })
        })
    }

    pub fn visits(&self) -> Vec<VisitStats> {
        let usage: HashMap<i64, (i64, f64, i64)> = self
            .rows(
                "SELECT run, COUNT(*), SUM(seconds), SUM(COALESCE(prompt_tokens, 0) + COALESCE(answer_tokens, 0)) FROM llm_usage WHERE website = ?1 GROUP BY run",
                [&self.website],
                |r| Ok((r.get(0)?, (r.get(1)?, r.get::<_, Option<f64>>(2)?.unwrap_or(0.0), r.get::<_, Option<i64>>(3)?.unwrap_or(0)))),
            )
            .into_iter()
            .collect();
        self.rows("SELECT run, started, ended, actions, new_edges, surprises FROM runs WHERE website = ?1 ORDER BY run", [&self.website], |r| {
            let run: i64 = r.get(0)?;
            let (llm_calls, llm_seconds, llm_tokens) = usage.get(&run).copied().unwrap_or_default();
            Ok(VisitStats {
                run,
                started: r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                ended: r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                actions: r.get::<_, Option<i64>>(3)?.unwrap_or(0),
                new_relationships: r.get::<_, Option<i64>>(4)?.unwrap_or(0),
                surprises: r.get::<_, Option<i64>>(5)?.unwrap_or(0),
                llm_calls,
                llm_seconds: (llm_seconds * 10.0).round() / 10.0,
                llm_tokens,
            })
        })
    }

    /// Each flow's verdict per visit, oldest first, from the observation log. Within a visit the last result counts.
    fn history(&self) -> HashMap<String, Vec<(i64, String)>> {
        let mut by_flow: HashMap<String, Vec<(i64, String)>> = HashMap::new();
        let rows = self.rows("SELECT flow, run, verdict FROM observations WHERE website = ?1 ORDER BY id", [&self.website], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, Option<i64>>(1)?.unwrap_or(0), r.get::<_, Option<String>>(2)?.unwrap_or_default()))
        });
        for (flow, visit, verdict) in rows {
            let visits = by_flow.entry(flow).or_default();
            match visits.last_mut() {
                Some((v, last)) if *v == visit => *last = verdict,
                _ => visits.push((visit, verdict)),
            }
        }
        by_flow
    }

    /// Flows that broke or were fixed between the last two visits that judged them, read from the observation log.
    pub fn changes(&self) -> Vec<Change> {
        let observed = self.rows("SELECT flow, run, verdict FROM observations WHERE website = ?1 ORDER BY id", [&self.website], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, Option<i64>>(1)?.unwrap_or(0), r.get::<_, Option<String>>(2)?.unwrap_or_default()))
        });
        let flows: HashMap<String, Flow> = self.flows().into_iter().map(|f| (f.id.clone(), f)).collect();
        changes_from(&observed)
            .into_iter()
            .filter_map(|(flow_id, kind, before_visit, after_visit)| {
                let flow = flows.get(&flow_id)?;
                Some(Change { goal: flow.goal.clone(), page: flow.page.clone(), intent: flow.intent.clone(), flow_id, kind, before_visit, after_visit })
            })
            .collect()
    }

    /// The agent's own write-up, `site_knowledge.md`, if it wrote one.
    pub fn agent_report(project: &Project) -> Option<String> {
        std::fs::read_to_string(paths::site_dir(&project.url)?.join("site_knowledge.md")).ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seen(rows: &[(&str, i64, &str)]) -> Vec<(String, i64, String)> {
        rows.iter().map(|(f, v, d)| (f.to_string(), *v, d.to_string())).collect()
    }

    #[test]
    fn a_flow_that_worked_then_failed_broke_and_unclear_says_nothing() {
        let changes = changes_from(&seen(&[
            ("login", 1, "worked"), ("login", 2, "worked"), ("login", 3, "did_not_work"),
            ("search", 1, "did_not_work"), ("search", 2, "unclear"), ("search", 3, "worked"),
            ("basket", 1, "worked"), ("basket", 2, "unclear"),
            ("retry", 2, "did_not_work"), ("retry", 2, "worked"), ("retry", 3, "worked"),
        ]));
        assert_eq!(changes, vec![
            ("login".into(), "broke".into(), 2, 3),
            ("search".into(), "fixed".into(), 1, 3),
        ], "a visit counts by its last result, so a retry that worked within visit 2 is no change");
    }
}
