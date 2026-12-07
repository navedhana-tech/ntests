//! What the agents learned about a site, read from the knowledge package they export after every visit
//! (`<data>/projects/<project id>/website_knowledge/`, described in docs/ARCHITECTURE.md). The package is the agents'
//! published contract, so their database can change without this file changing. Every read is forgiving: a file or a
//! field that isn't there reads as empty, never as a crash.

use crate::models::Project;
use crate::{Result, paths};
use serde::Serialize;
use serde_json::Value;
use std::collections::HashMap;
use std::path::PathBuf;

pub struct Site {
    dir: PathBuf,
}

#[derive(Debug, Clone, Serialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct Overview {
    pub purpose: String,
    pub journeys: Vec<String>,
    /// Rules the site showed: validation rules and business rules that were observed or inferred, never guessed
    pub rules: Vec<String>,
    pub questions: Vec<String>,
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
    /// 0 to 1: how often what the agents read of the page held
    pub confidence: f64,
    pub flows: u32,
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
    /// How sure: observed, inferred, unverified, contradicted or stale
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
    /// Names of the fields filled; the values stay with the agents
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

/// One kind of page as last checked: accessibility rules it fails, speed past Google's "poor" lines, and how much its look
/// changed since the visit before (0 to 1). From the learner's `quality/pages.json`.
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PageQuality {
    pub page: String,
    pub run: i64,
    pub issues: Vec<QualityIssue>,
    pub slow: Vec<String>,
    pub looks_changed: Option<f64>,
}

#[derive(Debug, Clone, Serialize)]
pub struct QualityIssue {
    pub rule: String,
    pub severity: String,
    pub example: String,
    pub count: i64,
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

pub(crate) fn quality_of(pages: &Value) -> Vec<PageQuality> {
    let list = |v: &Value, key: &str| v.get(key).and_then(Value::as_array).cloned().unwrap_or_default();
    pages
        .as_array()
        .into_iter()
        .flatten()
        .map(|p| PageQuality {
            page: text(p, "page"),
            run: int(p, "run"),
            issues: list(p, "issues").iter().map(|i| QualityIssue { rule: text(i, "rule"), severity: text(i, "severity"), example: text(i, "example"), count: int(i, "count") }).collect(),
            slow: list(p, "slow").iter().filter_map(|s| s.as_str().map(String::from)).collect(),
            looks_changed: p.get("looks_changed").and_then(Value::as_f64),
        })
        .collect()
}

// Reading JSON values that may be missing or of another type, as the package grows
fn text(v: &Value, key: &str) -> String {
    match v.get(key) {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Null) | None => String::new(),
        Some(other) => other.to_string(),
    }
}

fn int(v: &Value, key: &str) -> i64 {
    v.get(key).and_then(|x| x.as_i64().or_else(|| x.as_f64().map(|f| f as i64)).or_else(|| x.as_bool().map(i64::from))).unwrap_or(0)
}

fn float(v: &Value, key: &str) -> f64 {
    v.get(key).and_then(Value::as_f64).unwrap_or(0.0)
}

/// A list of strings, also when stored as JSON text inside the JSON.
fn strings(v: &Value, key: &str) -> Vec<String> {
    let value = match v.get(key) {
        Some(Value::String(s)) => serde_json::from_str(s).unwrap_or(Value::Null),
        Some(other) => other.clone(),
        None => Value::Null,
    };
    match value {
        Value::Array(items) => items.into_iter().map(|i| i.as_str().map(String::from).unwrap_or_else(|| i.to_string())).collect(),
        _ => vec![],
    }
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
    /// What is known about a project's site, or None if the agents haven't exported anything for it yet.
    pub fn open(project: &Project) -> Result<Option<Site>> {
        let dir = paths::knowledge_dir(&project.id);
        Ok(dir.join("manifest.json").is_file().then_some(Site { dir }))
    }

    /// One file of the package as a JSON value; Null when it isn't there or can't be read.
    fn read(&self, name: &str) -> Value {
        std::fs::read_to_string(self.dir.join(name)).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or(Value::Null)
    }

    fn list(&self, name: &str) -> Vec<Value> {
        match self.read(name) {
            Value::Array(items) => items,
            _ => vec![],
        }
    }

    pub fn goals(&self) -> HashMap<String, String> {
        self.list("behaviour/flows.json").iter().map(|f| (text(f, "id"), text(f, "goal"))).collect()
    }

    fn component_names(&self) -> HashMap<String, String> {
        self.list("components/component_inventory.json").iter().map(|c| (text(c, "id"), text(c, "name"))).collect()
    }

    /// The observation log as (flow, visit, verdict), oldest first.
    fn verdicts(&self) -> Vec<(String, i64, String)> {
        self.list("evidence/observations.json").iter().map(|o| (text(o, "flow"), int(o, "run"), text(o, "verdict"))).collect()
    }

    fn claim_texts(&self, name: &str) -> Vec<String> {
        self.list(name).iter().filter(|c| matches!(text(c, "status").as_str(), "observed" | "inferred")).map(|c| text(c, "claim")).collect()
    }

    pub fn overview(&self) -> Overview {
        let profile = self.read("website_profile.json");
        let flows = self.list("behaviour/flows.json");
        let visits = self.list("history/visits.json");
        let count = |verdict: &str| flows.iter().filter(|f| text(f, "verdict") == verdict).count() as u32;
        let mut rules = self.claim_texts("application_data/validation_rules.json");
        rules.extend(self.claim_texts("business_knowledge/business_rules.json"));
        Overview {
            purpose: text(&profile, "purpose"),
            journeys: strings(&profile, "journeys"),
            rules,
            questions: strings(&profile, "questions"),
            visits: visits.iter().filter(|v| !text(v, "ended").is_empty()).count() as u32,
            pages: self.list("structure/pages.json").iter().filter(|p| !text(p, "purpose").is_empty()).count() as u32,
            flows_worked: count("worked"),
            flows_broken: count("did_not_work"),
            flows_unclear: count("unclear"),
            flows_untried: flows.iter().filter(|f| int(f, "times_done") == 0 && text(f, "status") == "todo").count() as u32,
            needs_login: flows.iter().filter(|f| text(f, "status") == "needs_login").count() as u32,
            controls_known: self.list("components/component_inventory.json").len() as u32,
            test_accounts: self.test_accounts().len() as u32,
            last_visit: visits.iter().map(|v| text(v, "ended")).filter(|e| !e.is_empty()).max(),
        }
    }

    pub fn pages(&self) -> Vec<Page> {
        let mut flows: HashMap<String, u32> = HashMap::new();
        for f in self.list("behaviour/flows.json") {
            *flows.entry(text(&f, "page")).or_default() += 1;
        }
        let mut pages: Vec<Page> = self
            .list("structure/pages.json")
            .iter()
            .map(|p| {
                let page = text(p, "route");
                Page { flows: flows.get(&page).copied().unwrap_or(0), purpose: text(p, "purpose"), confidence: float(p, "confidence"), page }
            })
            .collect();
        pages.sort_by(|a, b| a.page.cmp(&b.page));
        pages
    }

    pub fn flows(&self) -> Vec<Flow> {
        let history = self.history();
        let mut flows: Vec<Flow> = self
            .list("behaviour/flows.json")
            .iter()
            .map(|f| {
                let id = text(f, "id");
                let steps = f.get("steps").and_then(Value::as_array).map_or(vec![], |steps| {
                    steps.iter().map(|s| if text(s, "name").is_empty() { text(s, "component") } else { text(s, "name") }).collect()
                });
                Flow {
                    page: text(f, "page"),
                    goal: text(f, "goal"),
                    importance: int(f, "importance"),
                    intent: Some(text(f, "intent")).filter(|i| !i.is_empty()).unwrap_or_else(|| "normal".into()),
                    verdict: text(f, "verdict"),
                    status: text(f, "status"),
                    last_result: text(f, "last_result"),
                    times_done: int(f, "times_done"),
                    last_run: int(f, "last_visit"),
                    steps,
                    requires: strings(f, "requires"),
                    produces: strings(f, "produces"),
                    history: history.get(&id).cloned().unwrap_or_default(),
                    id,
                }
            })
            .collect();
        flows.sort_by(|a, b| b.importance.cmp(&a.importance).then_with(|| a.page.cmp(&b.page)).then_with(|| a.goal.cmp(&b.goal)));
        flows
    }

    pub fn journeys(&self) -> Vec<Journey> {
        let goals = self.goals();
        let name = |id: &str| goals.get(id).cloned().unwrap_or_else(|| "a flow no longer known".into());
        self.list("behaviour/workflows.json")
            .iter()
            .map(|j| Journey {
                goal: text(j, "goal"),
                steps: strings(j, "steps").iter().map(|s| name(s)).collect(),
                verdict: text(j, "verdict"),
                failed_at: Some(text(j, "failed_at")).filter(|s| !s.is_empty()).map(|s| name(&s)).unwrap_or_default(),
                times_run: int(j, "times_run"),
                last_run: int(j, "last_visit"),
            })
            .collect()
    }

    /// What the site showed about its fields: required, a pattern, a length. From the validation rule claims.
    pub fn field_rules(&self) -> Vec<FieldRule> {
        let names = self.component_names();
        let mut rules: Vec<FieldRule> = self
            .list("application_data/validation_rules.json")
            .iter()
            .map(|c| {
                let field = text(c, "subject");
                FieldRule { field: names.get(&field).filter(|n| !n.is_empty()).cloned().unwrap_or(field), rule: text(c, "claim"), value: text(c, "status") }
            })
            .collect();
        rules.sort_by(|a, b| a.field.cmp(&b.field));
        rules
    }

    /// Accounts the agents made on the site: the email of each, and the visit it was made in. Passwords stay with them.
    pub fn test_accounts(&self) -> Vec<(String, i64)> {
        let mut accounts: Vec<(String, i64)> = vec![];
        for row in self.list("application_data/test_data.json") {
            let email = row.get("vals").and_then(Value::as_object).and_then(|v| v.values().filter_map(Value::as_str).find(|s| s.contains('@')).map(String::from));
            if let Some(email) = email.filter(|e| !accounts.iter().any(|(a, _)| a == e)) {
                accounts.push((email, int(&row, "run")));
            }
        }
        accounts.sort_by_key(|a| a.1);
        accounts
    }

    pub fn observations(&self, limit: u32, offset: u32) -> Vec<Observation> {
        let names = self.component_names();
        self.list("evidence/observations.json")
            .iter()
            .rev()
            .skip(offset as usize)
            .take(limit as usize)
            .map(|o| Observation {
                id: int(o, "id"),
                run: int(o, "run"),
                goal: text(o, "goal"),
                intent: text(o, "intent"),
                page: text(o, "page"),
                went_to: text(o, "went_to"),
                reply: strings(o, "reply"),
                tone: text(o, "tone"),
                calls: strings(o, "calls"),
                verdict: text(o, "verdict"),
                explanation: text(o, "explanation"),
                fields: o.get("typed").and_then(Value::as_object).map_or(vec![], |typed| typed.keys().map(|k| names.get(k).cloned().unwrap_or_else(|| k.clone())).collect()),
            })
            .collect()
    }

    pub fn data_flow(&self) -> Vec<DataFlow> {
        let names = self.component_names();
        self.list("application_data/data_flow.json")
            .iter()
            .map(|d| {
                let field = text(d, "field");
                DataFlow { field: names.get(&field).cloned().unwrap_or(field), from_page: text(d, "from_page"), to_page: text(d, "to_page"), seen: int(d, "seen") }
            })
            .collect()
    }

    pub fn data_checks(&self) -> Vec<DataCheck> {
        let goals = self.goals();
        self.list("behaviour/data_checks.json")
            .iter()
            .map(|c| {
                let flow = text(c, "flow");
                DataCheck { flow: goals.get(&flow).cloned().unwrap_or(flow), kind: text(c, "kind"), passed: int(c, "passed") != 0, detail: text(c, "detail"), run: int(c, "run") }
            })
            .collect()
    }

    pub fn page_quality(&self) -> Vec<PageQuality> {
        quality_of(&self.read("quality/pages.json"))
    }

    pub fn surprises(&self) -> Vec<Surprise> {
        let names = self.component_names();
        self.list("behaviour/surprises.json")
            .iter()
            .map(|s| {
                let component = text(s, "component");
                Surprise { run: int(s, "run"), component: names.get(&component).cloned().unwrap_or(component), expected: text(s, "expected"), actual: text(s, "actual") }
            })
            .collect()
    }

    pub fn visits(&self) -> Vec<VisitStats> {
        self.list("history/visits.json")
            .iter()
            .map(|v| VisitStats {
                run: int(v, "run"),
                started: text(v, "started"),
                ended: text(v, "ended"),
                actions: int(v, "actions"),
                new_relationships: int(v, "new_edges"),
                surprises: int(v, "surprises"),
                llm_calls: int(v, "llm_calls"),
                llm_seconds: float(v, "llm_seconds"),
                llm_tokens: int(v, "llm_tokens"),
            })
            .collect()
    }

    /// Each flow's verdict per visit, oldest first, from the observation log. Within a visit the last result counts.
    fn history(&self) -> HashMap<String, Vec<(i64, String)>> {
        let mut by_flow: HashMap<String, Vec<(i64, String)>> = HashMap::new();
        for (flow, visit, verdict) in self.verdicts() {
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
        let flows: HashMap<String, Flow> = self.flows().into_iter().map(|f| (f.id.clone(), f)).collect();
        changes_from(&self.verdicts())
            .into_iter()
            .filter_map(|(flow_id, kind, before_visit, after_visit)| {
                let flow = flows.get(&flow_id)?;
                Some(Change { goal: flow.goal.clone(), page: flow.page.clone(), intent: flow.intent.clone(), flow_id, kind, before_visit, after_visit })
            })
            .collect()
    }

    /// The learning agent's own write-up, `site_knowledge.md`, if it wrote one.
    pub fn agent_report(project: &Project) -> Option<String> {
        std::fs::read_to_string(paths::project_dir(&project.id).join("site_knowledge.md")).ok()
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

    #[test]
    fn missing_or_odd_fields_read_as_empty() {
        let v: Value = serde_json::json!({"a": "x", "n": 2.0, "b": true, "l": "[\"p\", \"q\"]", "m": ["r"]});
        assert_eq!((text(&v, "a"), text(&v, "none"), int(&v, "n"), int(&v, "b")), ("x".into(), String::new(), 2, 1));
        assert_eq!((strings(&v, "l"), strings(&v, "m"), strings(&v, "a")), (vec!["p".to_string(), "q".into()], vec!["r".to_string()], vec![]));
    }
}
