//! The agent's printed lines, read as events. Any agent can print one JSON object per line, as described in
//! docs/AGENT_PROTOCOL.md, and is read without the app knowing its wording. The site learner prints text, so this is
//! also the one place that knows the wording of `run_learning_agent.py`'s output. A line nobody recognizes is still
//! kept, as `output`, so nothing the agent says is lost.

use regex::Regex;
use serde::{Deserialize, Serialize};
use std::sync::LazyLock;

/// The kinds of event, which are also the `type`s an agent may print.
pub const KINDS: [&str; 21] = [
    "visit", "page_opened", "page_understood", "flow_started", "flow_result", "understood", "refused", "surprise", "experiment",
    "journey", "overview", "model", "error", "fatal", "note", "summary", "done", "output", "finding",
    "approval_needed", "approval_answered",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Default)]
#[serde(rename_all = "camelCase", default)]
pub struct Event {
    /// One of KINDS. An agent's JSON names it `type`.
    #[serde(alias = "type")]
    pub kind: String,
    /// What happened in a sentence; a finding's title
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
    /// For a finding: high, medium or low
    #[serde(skip_serializing_if = "Option::is_none")]
    pub severity: Option<String>,
    /// For a finding: where, like /checkout
    #[serde(skip_serializing_if = "Option::is_none")]
    pub page: Option<String>,
    /// For a finding: what was seen
    #[serde(skip_serializing_if = "Option::is_none")]
    pub evidence: Option<String>,
    /// For a finding: what a tester should do to confirm it
    #[serde(skip_serializing_if = "Option::is_none")]
    pub next_step: Option<String>,
    /// For approval_needed: the question's id, to answer it with `answer_approval`
    #[serde(skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
}

/// Messages of the protocol itself, which are not something that happened in the run
pub const PROTOCOL_TYPES: [&str; 4] = ["hello", "heartbeat", "welcome", "cancel"];

/// A version 2 envelope (`{"v": 2, "type", "data": {...}}`, docs/AGENT_PROTOCOL_V2.md) as the flat object of version 1.
/// None when the line is not one.
fn unwrap_envelope(value: &serde_json::Value) -> Option<serde_json::Value> {
    let version = value.get("v")?.as_u64()?;
    if version < 2 {
        return None;
    }
    let mut flat = value.get("data").and_then(|d| d.as_object()).cloned().unwrap_or_default();
    flat.insert("type".into(), value.get("type").cloned().unwrap_or_default());
    Some(serde_json::Value::Object(flat))
}

/// Whether a printed line is an agent's version 2 hello, after which its plain lines are only output.
pub fn is_hello(line: &str) -> bool {
    let line = line.trim();
    line.starts_with('{')
        && serde_json::from_str::<serde_json::Value>(line).is_ok_and(|v| v.get("v").and_then(|x| x.as_u64()).is_some_and(|x| x >= 2) && v.get("type").and_then(|t| t.as_str()) == Some("hello"))
}

/// A line an agent printed as JSON. A type the app doesn't know yet still shows, as a note.
fn from_json(line: &str) -> Option<Event> {
    let value: serde_json::Value = serde_json::from_str(line).ok()?;
    let value = unwrap_envelope(&value).unwrap_or(value);
    let mut event: Event = serde_json::from_value(value).ok()?;
    if event.kind.is_empty() || PROTOCOL_TYPES.contains(&event.kind.as_str()) {
        return None;
    }
    if !KINDS.contains(&event.kind.as_str()) {
        event.text = if event.text.is_empty() { event.kind.clone() } else { event.text };
        event.kind = "note".into();
    }
    if event.verdict.as_deref().is_some_and(|v| !["worked", "did_not_work", "unclear"].contains(&v)) {
        event.verdict = None;
    }
    Some(event)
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

/// One printed line of an agent that said a version 2 hello: JSON is its events, and anything else is output, never guessed
/// from its wording. A traceback is still an error, as a crash prints one whatever the agent meant to say.
pub fn parse_v2(raw: &str) -> Option<Event> {
    let line = ANSI.replace_all(raw, "");
    let text = line.trim();
    if text.is_empty() {
        return None;
    }
    if text.starts_with('{') {
        if let Some(event) = from_json(text) {
            return Some(event);
        }
        if serde_json::from_str::<serde_json::Value>(text).is_ok() {
            return None; // a protocol message, like a heartbeat
        }
    }
    Some(event(if text.starts_with("Traceback") { "error" } else { "output" }, text))
}

/// Every line of a run, read as version 2 once the agent said its hello, and as version 1 before.
pub fn parse_all<'a>(lines: impl IntoIterator<Item = &'a str>) -> Vec<Event> {
    let mut v2 = false;
    lines.into_iter().filter_map(|line| {
        v2 = v2 || is_hello(line);
        if v2 { parse_v2(line) } else { parse(line) }
    }).collect()
}

/// One printed line as an event, as version 1 agents print them. None for a blank line.
pub fn parse(raw: &str) -> Option<Event> {
    let line = ANSI.replace_all(raw, "");
    let line = line.trim_end();
    if line.trim().is_empty() {
        return None;
    }
    let indent = line.len() - line.trim_start().len();
    let text = line.trim_start();
    if text.starts_with('{') {
        if let Some(event) = from_json(text) {
            return Some(event);
        }
    }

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

/// The sentence a run ends with, from its last events. `own_words` is for an agent whose visits are only a step of its
/// work, like the Playwright tests' repair visit: it ends with what it said last, not with visits and flows.
pub fn ending(events: &[Event], exit_code: Option<i32>, own_words: bool) -> String {
    if let Some(fatal) = events.iter().rev().find(|e| e.kind == "fatal") {
        return format!("Stopped before opening the browser: {}", fatal.text);
    }
    let count = |n: usize, one: &str, many: &str| format!("{n} {}", if n == 1 { one } else { many });
    let visits = count(events.iter().filter(|e| e.kind == "visit").count(), "visit", "visits");
    let flows = count(events.iter().filter(|e| e.kind == "flow_started").count(), "flow", "flows");
    let broken = events.iter().filter(|e| e.kind == "flow_result" && e.verdict.as_deref() == Some("did_not_work")).count();
    let found = match events.iter().filter(|e| e.kind == "finding").count() {
        0 => String::new(),
        n => format!(", {}", count(n, "finding reported", "findings reported")),
    };
    // An agent that doesn't visit or try flows, like a checker, ends with its own words
    if own_words || !events.iter().any(|e| e.kind == "visit" || e.kind == "flow_started") {
        let done = events.iter().rev().find(|e| e.kind == "done").map_or("Done".to_string(), |e| e.text.clone());
        return match exit_code {
            Some(0) => format!("{done}{found}"),
            Some(code) => format!("Ended with an error (exit code {code}){found}"),
            None => format!("Ended{found}"),
        };
    }
    match exit_code {
        Some(0) => format!("{visits}, {flows} run, {broken} did not work{found}"),
        Some(code) => format!("Ended with an error (exit code {code}) after {visits} visits and {flows} flows"),
        None => format!("Ended after {visits} visits and {flows} flows"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn version_2_envelopes_are_read_and_plain_lines_after_a_hello_are_only_output() {
        let lines = [
            "=== Run 1: https://shop.test/ (up to 5 actions) ===",
            r#"{"v": 2, "seq": 1, "type": "hello", "data": {"agent": "qa learn", "protocol": {"min": 1, "max": 2}}}"#,
            r#"{"v": 2, "seq": 2, "type": "flow_started", "data": {"text": "Sign in", "importance": 4, "replay": true}}"#,
            "  Trying [3] Looks like a flow but is only output now",
            r#"{"v": 2, "seq": 3, "type": "heartbeat", "data": {}}"#,
            r#"{"v": 2, "seq": 4, "type": "welcome", "data": {"run": "r1"}}"#,
            r#"{"v": 2, "seq": 5, "type": "finding", "data": {"text": "No alt", "severity": "low", "nextStep": "Look"}}"#,
            r#"{"v": 2, "seq": 6, "type": "brand_new", "data": {"text": "Something new"}}"#,
            "Traceback (most recent call last):",
        ];
        let events = parse_all(lines);
        let kinds: Vec<_> = events.iter().map(|e| e.kind.as_str()).collect();
        assert_eq!(kinds, ["visit", "flow_started", "output", "finding", "note", "error"]);
        assert_eq!((events[1].importance, events[1].replay), (Some(4), true));
        assert_eq!(events[3].next_step.as_deref(), Some("Look"));
        assert_eq!(events[4].text, "Something new");
        assert!(is_hello(lines[1]) && !is_hello(lines[2]));
    }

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
    fn an_agent_can_print_json_lines() {
        let finding = parse(r#"{"type":"finding","text":"Images without alt text","severity":"low","page":"/","evidence":"3 of 12","nextStep":"Add alt text","extra":1}"#).unwrap();
        assert_eq!((finding.kind.as_str(), finding.severity.as_deref(), finding.next_step.as_deref()), ("finding", Some("low"), Some("Add alt text")));
        let result = parse(r#"  {"type":"flow_result","text":"Signed in","verdict":"worked"}"#).unwrap();
        assert_eq!(result.verdict.as_deref(), Some("worked"));
        assert_eq!(parse(r#"{"type":"flow_result","text":"?","verdict":"great"}"#).unwrap().verdict, None);
        let unknown = parse(r#"{"type":"progress_bar"}"#).unwrap();
        assert_eq!((unknown.kind.as_str(), unknown.text.as_str()), ("note", "progress_bar"));
        assert_eq!(parse(r#"{"no":"type"}"#).unwrap().kind, "output", "JSON that isn't an event is kept as printed");
        assert_eq!(parse("{ not json").unwrap().kind, "output");
    }

    #[test]
    fn a_run_ends_with_a_sentence() {
        let events: Vec<Event> = ["=== Run 1: https://x/ (up to 5 actions) ===", "  Trying [3] Save", "    nothing visible [did_not_work]"]
            .iter()
            .filter_map(|l| parse(l))
            .collect();
        assert_eq!(ending(&events, Some(0), false), "1 visit, 1 flow run, 1 did not work");
        assert!(ending(&[event("fatal", "no model")], Some(1), false).contains("no model"));
        // A repair's learner visit says its own done first; the repair's result is the last word
        let repair = [&events[..], &[event("done", "Learned over 1 visit"), event("finding", "Playwright test fails: Register"),
            event("done", "2 Playwright test(s) failed: 1 repaired, 1 likely bugs")]].concat();
        assert_eq!(ending(&repair, Some(0), true), "2 Playwright test(s) failed: 1 repaired, 1 likely bugs, 1 finding reported");
    }
}
