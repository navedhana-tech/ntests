//! Findings: what a tester should look at, drawn from the evidence the agent kept. Each has a stable id, so how a person
//! triaged it (open, not a bug, fixed) holds across runs. These are evidence, not judged bugs: the screens say so.

use crate::events::Event;
use crate::knowledge::{Change, PageQuality, Site};
use crate::runner;
use std::collections::HashMap;
use crate::models::Project;
use crate::store::Store;
use crate::Result;
use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Finding {
    pub id: String,
    /// regression, broken_flow, accepted_bad_input, page_error, data_check, broken_journey, changed_behaviour, or
    /// reported: printed by an agent as a finding
    pub kind: String,
    /// high, medium or low
    pub severity: String,
    pub title: String,
    pub page: String,
    pub evidence: String,
    /// What a tester should do to confirm it
    pub next_step: String,
    /// The agent that found it: the site learner for what it learned, or the agent that reported it
    pub agent: String,
    pub last_seen_visit: i64,
    /// The learned flow it is about, or empty: what the agent revises when a person triages it (see `write_corrections`)
    pub flow: String,
    /// open, not_a_bug or fixed
    pub status: String,
    pub note: String,
}

fn stable_id(parts: &[&str]) -> String {
    // FNV-1a: stable across builds and platforms, unlike the standard hasher
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in parts.join("\u{1f}").bytes() {
        hash ^= byte as u64;
        hash = hash.wrapping_mul(0x0100_0000_01b3);
    }
    format!("f{hash:016x}")
}

fn page_errors(result: &str) -> Option<&str> {
    result.split(" | ").find_map(|part| part.strip_prefix("page errors: "))
}

pub fn of_site(site: &Site) -> Vec<Finding> {
    let mut found = of_quality(&site.page_quality());
    let mut add = |kind: &str, severity: &str, title: String, page: String, evidence: String, next_step: &str, visit: i64, key: &str, flow: &str| {
        found.push(Finding {
            id: stable_id(&[kind, key]),
            kind: kind.into(),
            severity: severity.into(),
            title,
            page,
            evidence,
            next_step: next_step.into(),
            agent: crate::agents::LEARNER.into(),
            last_seen_visit: visit,
            flow: flow.into(),
            status: "open".into(),
            note: String::new(),
        });
    };
    // A flow that worked before and fails now is the most useful thing to tell a developer after a change
    let broke: HashMap<String, Change> = site.changes().into_iter().filter(|c| c.kind == "broke").map(|c| (c.flow_id.clone(), c)).collect();
    for flow in site.flows() {
        if let Some(change) = broke.get(&flow.id).filter(|_| flow.verdict == "did_not_work") {
            let (title, next_step) = if flow.intent == "negative" {
                (format!("Stopped refusing bad input: {}", flow.goal), "Enter the same wrong value by hand. It was refused before; find the change that let it through.")
            } else {
                (format!("Worked before, broken now: {}", flow.goal), "Do the same steps by hand, then look at what changed since the visit where it worked.")
            };
            add(
                "regression",
                "high",
                title,
                flow.page.clone(),
                format!("Worked on visit {}, failed on visit {}. Last result: {}", change.before_visit, change.after_visit, flow.last_result),
                next_step,
                flow.last_run,
                &flow.id,
                &flow.id,
            );
            continue;
        }
        if flow.verdict == "did_not_work" && flow.intent == "normal" {
            add(
                "broken_flow",
                if flow.importance >= 4 { "high" } else { "medium" },
                format!("Did not work: {}", flow.goal),
                flow.page.clone(),
                flow.last_result.clone(),
                "Do the same steps by hand. If it works for a person, the agent misread the page; if not, it is a bug.",
                flow.last_run,
                &flow.id,
                &flow.id,
            );
        }
        if flow.verdict == "did_not_work" && flow.intent == "negative" {
            add(
                "accepted_bad_input",
                "medium",
                format!("Accepted what it should refuse: {}", flow.goal),
                flow.page.clone(),
                flow.last_result.clone(),
                "Enter the same wrong value by hand. The site should refuse it with a message.",
                flow.last_run,
                &flow.id,
                &flow.id,
            );
        }
        if let Some(errors) = page_errors(&flow.last_result) {
            add(
                "page_error",
                "medium",
                format!("Errors in the page after: {}", flow.goal),
                flow.page.clone(),
                errors.to_string(),
                "Open the browser console on this page and repeat the flow.",
                flow.last_run,
                &format!("{}{errors}", flow.id),
                &flow.id,
            );
        }
    }
    for check in site.data_checks().into_iter().filter(|c| !c.passed) {
        add(
            "data_check",
            "high",
            format!("Wrong data after: {}", check.flow),
            String::new(),
            format!("{} check: {}", check.kind, check.detail),
            "Repeat the flow and compare what the page shows with what was done.",
            check.run,
            &format!("{}{}", check.flow, check.kind),
            "",
        );
    }
    for journey in site.journeys().into_iter().filter(|j| j.verdict == "did_not_work") {
        add(
            "broken_journey",
            "high",
            format!("Journey broke: {}", journey.goal),
            String::new(),
            format!("Steps: {}. Stopped at: {}", journey.steps.join(" -> "), journey.failed_at),
            "Walk the journey by hand, step by step, from a fresh browser.",
            journey.last_run,
            &journey.steps.join(">"),
            "",
        );
    }
    for surprise in site.surprises().into_iter().take(30) {
        add(
            "changed_behaviour",
            "low",
            format!("Behaved differently than before: {}", surprise.component),
            String::new(),
            format!("Expected {}, saw {}", surprise.expected, surprise.actual),
            "Check whether the site changed on purpose.",
            surprise.run,
            &format!("{}{}{}", surprise.component, surprise.expected, surprise.actual),
            "",
        );
    }
    // The same evidence seen in several places is one finding
    let mut seen = std::collections::HashSet::new();
    found.retain(|f| seen.insert(f.id.clone()));
    found
}

/// A page that looks this much different (share of its picture) from the visit before is worth a look
const LOOKS_CHANGED: f64 = 0.25;

/// What each kind of page is like to use: one finding per accessibility rule it fails, one if it is slow, one if it looks different.
fn of_quality(pages: &[PageQuality]) -> Vec<Finding> {
    let finding = |kind: &str, severity: &str, title: String, page: &PageQuality, evidence: String, next_step: &str, key: &str| Finding {
        id: stable_id(&[kind, &page.page, key]),
        kind: kind.into(),
        severity: severity.into(),
        title,
        page: page.page.clone(),
        evidence,
        next_step: next_step.into(),
        agent: crate::agents::LEARNER.into(),
        last_seen_visit: page.run,
        flow: String::new(),
        status: "open".into(),
        note: String::new(),
    };
    let mut found = vec![];
    for page in pages {
        for issue in &page.issues {
            found.push(finding(
                "accessibility",
                if issue.severity.is_empty() { "low" } else { &issue.severity },
                format!("{} on {}", issue.rule.replace('_', " "), page.page),
                page,
                format!("{} on the page, for example: {}", issue.count, issue.example),
                "Check it with a screen reader or the browser's accessibility panel, then fix the markup.",
                &issue.rule,
            ));
        }
        if !page.slow.is_empty() {
            found.push(finding("slow_page", "medium", format!("Slow page: {}", page.page), page, page.slow.join(", "),
                "Open it with the browser's performance panel and see what holds the first paint or moves the layout.", ""));
        }
        if let Some(share) = page.looks_changed.filter(|share| *share > LOOKS_CHANGED) {
            found.push(finding("looks_different", "low", format!("Looks different than last visit: {}", page.page), page,
                format!("{:.0}% of the page's picture changed", share * 100.0), "Compare it with the last visit's picture; a change not made on purpose is a bug.", ""));
        }
    }
    found
}

/// What an agent printed as `finding` events, as findings.
pub fn of_events(agent: &str, events: &[Event]) -> Vec<Finding> {
    let mut seen = std::collections::HashSet::new();
    events
        .iter()
        .filter(|e| e.kind == "finding" && !e.text.trim().is_empty())
        .map(|e| {
            let page = e.page.clone().unwrap_or_default();
            let severity = e.severity.as_deref().filter(|s| ["high", "medium", "low"].contains(s)).unwrap_or("medium");
            Finding {
                id: stable_id(&["reported", agent, &e.text, &page]),
                kind: "reported".into(),
                severity: severity.into(),
                title: e.text.clone(),
                page,
                evidence: e.evidence.clone().unwrap_or_default(),
                next_step: e.next_step.clone().unwrap_or_else(|| "Check it by hand on the page named.".into()),
                agent: agent.into(),
                last_seen_visit: e.number.map_or(0, i64::from),
                flow: String::new(),
                status: "open".into(),
                note: String::new(),
            }
        })
        .filter(|f| seen.insert(f.id.clone()))
        .collect()
}

/// A project's findings with their triage, most severe first: from what the agents learned about the site, and what
/// each agent reported in its latest completed run.
pub fn of_project(store: &Store, project: &Project) -> Result<Vec<Finding>> {
    let mut findings = Site::open(project)?.map(|site| of_site(&site)).unwrap_or_default();
    // ponytail: reads each agent's latest whole log on each call; keep reported findings in app.db if logs get large
    let mut latest: Vec<crate::models::Run> = vec![];
    for run in store.runs(Some(&project.id), 200)?.into_iter().filter(|r| r.status == "completed") {
        if !latest.iter().any(|l| l.agent_id == run.agent_id) {
            latest.push(run);
        }
    }
    for run in &latest {
        let known: std::collections::HashSet<String> = findings.iter().map(|f| f.id.clone()).collect();
        findings.extend(of_events(&run.agent_id, &runner::events_of(run)).into_iter().filter(|f| !known.contains(&f.id)));
    }
    let triage = store.triage(&project.id)?;
    for finding in &mut findings {
        if let Some((status, note, visit)) = triage.get(&finding.id) {
            if status == "fixed" && finding.last_seen_visit > *visit {
                // Seen failing on a visit after the one it was marked fixed on: the fix didn't hold
                finding.note = format!("Came back on visit {} after being marked fixed on visit {visit}. {note}", finding.last_seen_visit).trim().into();
                continue;
            }
            finding.status = status.clone();
            finding.note = note.clone();
        }
    }
    let rank = |s: &str| match s {
        "high" => 0,
        "medium" => 1,
        _ => 2,
    };
    findings.sort_by_key(|f| (f.status != "open", rank(&f.severity), -f.last_seen_visit));
    Ok(findings)
}

/// Triages a finding, from the screens or `ntests triage`, and tells the agents: what a person says about a flow's finding
/// is written to the project folder's `corrections.json`, which the site learner reads before each visit.
pub fn triage(store: &Store, project: &Project, finding_id: &str, status: &str, note: &str) -> Result<()> {
    let visit = of_project(store, project)?.into_iter().find(|f| f.id == finding_id).map_or(0, |f| f.last_seen_visit);
    store.set_triage(&project.id, finding_id, status, note, visit)?;
    write_corrections(&crate::paths::project_dir(&project.id), &of_project(store, project)?)
}

/// Every triaged finding about a flow, for the agent. Only those still triaged are written, so one put back to open is taken back.
pub fn write_corrections(dir: &std::path::Path, findings: &[Finding]) -> Result<()> {
    let corrections: Vec<_> = findings
        .iter()
        .filter(|f| f.status != "open" && !f.flow.is_empty())
        .map(|f| serde_json::json!({"finding": f.id, "flow": f.flow, "kind": f.kind, "status": f.status, "note": f.note, "visit": f.last_seen_visit}))
        .collect();
    std::fs::create_dir_all(dir)?;
    std::fs::write(dir.join("corrections.json"), serde_json::to_string_pretty(&corrections).unwrap_or_else(|_| "[]".into()))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ids_are_stable_and_page_errors_are_read() {
        assert_eq!(stable_id(&["a", "b"]), stable_id(&["a", "b"]));
        assert_ne!(stable_id(&["a", "b"]), stable_id(&["ab", ""]));
        assert_eq!(page_errors("goes to /x | page errors: HTTP 500 /api | site said (error): no"), Some("HTTP 500 /api"));
        assert_eq!(page_errors("goes to /x"), None);
    }

    fn finding(id: &str, kind: &str, flow: &str, status: &str) -> Finding {
        Finding {
            id: id.into(),
            kind: kind.into(),
            severity: "medium".into(),
            title: String::new(),
            page: String::new(),
            evidence: String::new(),
            next_step: String::new(),
            agent: crate::agents::LEARNER.into(),
            last_seen_visit: 4,
            flow: flow.into(),
            status: status.into(),
            note: "by hand".into(),
        }
    }

    #[test]
    fn only_triaged_findings_about_a_flow_reach_the_agent() {
        let dir = std::env::temp_dir().join(format!("ntests-corrections-{}", std::process::id()));
        let findings = [
            finding("f1", "broken_flow", "flow:a", "not_a_bug"),
            finding("f2", "accepted_bad_input", "flow:b", "open"),
            finding("f3", "data_check", "", "fixed"),
            finding("f4", "regression", "flow:c", "fixed"),
        ];
        write_corrections(&dir, &findings).unwrap();
        let written: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(dir.join("corrections.json")).unwrap()).unwrap();
        let ids: Vec<_> = written.as_array().unwrap().iter().map(|c| c["finding"].as_str().unwrap().to_string()).collect();
        assert_eq!(ids, ["f1", "f4"]);
        assert_eq!(written[0]["flow"], "flow:a");
        assert_eq!(written[0]["status"], "not_a_bug");
        assert_eq!(written[1]["visit"], 4);
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn page_quality_becomes_findings() {
        let pages = crate::knowledge::quality_of(&serde_json::json!([
            {"page": "/a", "run": 3, "issues": [{"rule": "image_without_alt", "severity": "medium", "example": "/logo.png", "count": 2}],
             "slow": ["lcp_ms 5000"], "looks_changed": 0.4},
            {"page": "/b", "run": 3, "issues": [], "slow": [], "looks_changed": 0.1}
        ]));
        let found = of_quality(&pages);
        let kinds: Vec<_> = found.iter().map(|f| f.kind.as_str()).collect();
        assert_eq!(kinds, ["accessibility", "slow_page", "looks_different"]);
        assert_eq!(found[0].title, "image without alt on /a");
        assert!(found[0].evidence.contains("/logo.png") && found[2].evidence.contains("40%"));
        assert_ne!(found[0].id, of_quality(&crate::knowledge::quality_of(&serde_json::json!([{"page": "/c", "issues": [{"rule": "image_without_alt"}]}])))[0].id);
    }
}
