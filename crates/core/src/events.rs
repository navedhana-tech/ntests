//! The agent's printed lines, read as events. This is the one place that knows the wording of
//! `run_learning_agent.py`'s output, so a change there means a change here only. A line nobody recognizes is still
//! kept, as `output`, so nothing the agent says is lost.

use regex::Regex;
use serde::Serialize;
use std::sync::LazyLock;

#[derive(Debug, Clone, Serialize, PartialEq, Default)]
#[serde(rename_all = "camelCase")]
pub struct Event {
    /// visit, page_opened, page_understood, flow_started, flow_result, understood, refused, surprise, experiment,
    /// journey, overview, model, error, fatal, note, summary, done, output
    pub kind: String,
    pub text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verdict: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub importance: Option<u32>,
    /// A rule the model drew from a result, for `understood`
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rule: Option<String>,
    /// For flow_started: whether it is a known flow checked again
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub replay: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub number: Option<u32>,
}

macro_rules! re {
    ($name:ident, $pattern:expr) => {
        static $name: LazyLock<Regex> = LazyLock::new(|| Regex::new($pattern).unwrap());
    };
}

re!(ANSI, r"\x1b\[[0-9;?]*[A-Za-z]");
re!(VISIT, r"^=== Run (\d+): (\S+) \(up to (\d+) actions\) ===$");
re!(FLOW, r"^(Trying|Checking) \[(\d+)\] (.+)$");
re!(VERDICT, r"^(.*?)\s*\[(worked|did_not_work|unclear)\]$");
re!(PAGE_LLM, r"^LLM on (\S+?): (.*)$");
re!(JOURNEY, r"^Journey (planned|step|worked|did not work): (.+)$");
re!(EXPERIMENT, r"^Experiment \((\w+)\): (.+)$");

fn event(kind: &str, text: impl Into<String>) -> Event {
    Event { kind: kind.into(), text: text.into(), ..Default::default() }
}

/// One printed line as an event. None for a blank line.
pub fn parse(raw: &str) -> Option<Event> {
    let line = ANSI.replace_all(raw, "");
    let line = line.trim_end();
    if line.trim().is_empty() {
        return None;
    }
    let indent = line.len() - line.trim_start().len();
    let text = line.trim_start();

    if let Some(c) = VISIT.captures(text) {
        return Some(Event { number: c[1].parse().ok(), ..event("visit", format!("Visit {} to {}", &c[1], &c[2])) });
    }
    if let Some(c) = FLOW.captures(text) {
        return Some(Event { importance: c[2].parse().ok(), replay: &c[1] == "Checking", ..event("flow_started", &c[3]) });
    }
    if let Some(rest) = text.strip_prefix("Understood: ") {
        let (meaning, rule) = match rest.split_once(" | rule: ") {
            Some((m, r)) => (m, Some(r.to_string())),
            None => (rest, None),
        };
        return Some(Event { rule, ..event("understood", meaning) });
    }
    if let Some(rest) = text.strip_prefix("Surprise: ") {
        return Some(event("surprise", rest));
    }
    if let Some(rest) = text.strip_prefix("Safety gate refused ") {
        return Some(event("refused", rest));
    }
    if let Some(c) = PAGE_LLM.captures(text) {
        return Some(event("page_understood", format!("{}: {}", &c[1], &c[2])));
    }
    if let Some(rest) = text.strip_prefix("Opening a page not seen yet: ") {
        return Some(event("page_opened", rest));
    }
    if let Some(c) = JOURNEY.captures(text) {
        let verdict = match &c[1] {
            "worked" => Some("worked".to_string()),
            "did not work" => Some("did_not_work".to_string()),
            _ => None,
        };
        return Some(Event { verdict, ..event("journey", format!("{}: {}", &c[1], &c[2])) });
    }
    if let Some(c) = EXPERIMENT.captures(text) {
        return Some(event("experiment", format!("{}: {}", &c[1], &c[2])));
    }
    if let Some(rest) = text.strip_prefix("Site overview: ") {
        return Some(event("overview", rest));
    }
    if text.starts_with("The local model") {
        return Some(event("model", text));
    }
    if let Some(rest) = text.strip_prefix("Stopped before opening the browser: ") {
        return Some(event("fatal", rest));
    }
    if let Some(rest) = text.strip_prefix("That step failed: ") {
        return Some(event("error", rest));
    }
    if let Some(rest) = text.strip_prefix("Everything learned: ") {
        return Some(event("done", rest));
    }
    if text.starts_with("Discipline: ") || text.starts_with("Coverage: ") || text.starts_with("Run |") || text.contains(" | ") && text.trim_start().chars().next().is_some_and(|c| c.is_ascii_digit()) {
        return Some(event("summary", text));
    }
    if text.starts_with("Traceback") || text.contains("Error:") && indent == 0 {
        return Some(event("error", text));
    }
    // The result of the flow just started: indented deeper, often ending with its verdict
    if indent >= 4 {
        if let Some(c) = VERDICT.captures(text) {
            return Some(Event { verdict: Some(c[2].to_string()), ..event("flow_result", &c[1]) });
        }
        return Some(event("flow_result", text));
    }
    if indent == 2 {
        return Some(event("note", text));
    }
    Some(event("output", text))
}

/// The sentence a run ends with, from its last events.
pub fn ending(events: &[Event], exit_code: Option<i32>) -> String {
    if let Some(fatal) = events.iter().rev().find(|e| e.kind == "fatal") {
        return format!("Stopped before opening the browser: {}", fatal.text);
    }
    let count = |n: usize, one: &str, many: &str| format!("{n} {}", if n == 1 { one } else { many });
    let visits = count(events.iter().filter(|e| e.kind == "visit").count(), "visit", "visits");
    let flows = count(events.iter().filter(|e| e.kind == "flow_started").count(), "flow", "flows");
    let broken = events.iter().filter(|e| e.kind == "flow_result" && e.verdict.as_deref() == Some("did_not_work")).count();
    match exit_code {
        Some(0) => format!("{visits}, {flows} run, {broken} did not work"),
        Some(code) => format!("Ended with an error (exit code {code}) after {visits} visits and {flows} flows"),
        None => format!("Ended after {visits} visits and {flows} flows"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_agents_lines_become_events() {
        let visit = parse("=== Run 2: https://shop.test/ (up to 40 actions) ===").unwrap();
        assert_eq!((visit.kind.as_str(), visit.number), ("visit", Some(2)));

        let flow = parse("  Checking [5] Sign in with the test account").unwrap();
        assert_eq!((flow.kind.as_str(), flow.importance, flow.replay), ("flow_started", Some(5), true));

        let result = parse("    goes to /account: My account | site said (success): My account [worked]").unwrap();
        assert_eq!(result.kind, "flow_result");
        assert_eq!(result.verdict.as_deref(), Some("worked"));
        assert!(result.text.ends_with("My account"));

        let unjudged = parse("    nothing visible").unwrap();
        assert_eq!((unjudged.kind.as_str(), unjudged.verdict), ("flow_result", None));

        let understood = parse("    Understood: Registering made an account | rule: An email registers once").unwrap();
        assert_eq!(understood.rule.as_deref(), Some("An email registers once"));

        assert_eq!(parse("    Safety gate refused Delete account: CONSEQUENTIAL_DATA_DESTRUCTION").unwrap().kind, "refused");
        assert_eq!(parse("  LLM on /basket: Review the items").unwrap().text, "/basket: Review the items");
        assert_eq!(parse("  Journey did not work: Sign in").unwrap().verdict.as_deref(), Some("did_not_work"));
        assert_eq!(parse("Stopped before opening the browser: The local model does not answer").unwrap().kind, "fatal");
        assert_eq!(parse("\x1b[32m  Opening a page not seen yet: https://x/a\x1b[0m").unwrap().kind, "page_opened");
        assert_eq!(parse("   1 |      40 |        12 |").unwrap().kind, "summary");
        assert_eq!(parse("   "), None);
        assert_eq!(parse("Something new the agent prints").unwrap().kind, "output");
    }

    #[test]
    fn a_run_ends_with_a_sentence() {
        let events: Vec<Event> = ["=== Run 1: https://x/ (up to 5 actions) ===", "  Trying [3] Save", "    nothing visible [did_not_work]"]
            .iter()
            .filter_map(|l| parse(l))
            .collect();
        assert_eq!(ending(&events, Some(0)), "1 visit, 1 flow run, 1 did not work");
        assert!(ending(&[event("fatal", "no model")], Some(1)).contains("no model"));
    }
}
