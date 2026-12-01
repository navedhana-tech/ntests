//! A project's report in Markdown, to share or attach to a ticket. Site text is quoted as plain text; secrets never
//! appear, as the app never holds them outside the keychain.

use crate::findings;
use crate::knowledge::Site;
use crate::models::Project;
use crate::store::Store;
use crate::Result;
use std::fmt::Write;

/// Keeps a site's text from breaking the Markdown table it sits in.
fn cell(text: &str) -> String {
    text.replace('|', "\\|").replace(['\n', '\r'], " ")
}

pub fn markdown(store: &Store, project: &Project) -> Result<String> {
    let mut out = String::new();
    let _ = writeln!(out, "# {}: test report\n", project.name);
    let _ = writeln!(out, "- Site: {}\n- Environment: {}\n- Report made: {}\n", project.url, project.environment, crate::store::now());
    let Some(site) = Site::open(project)? else {
        out.push_str("The agents have not visited this site yet.\n");
        return Ok(out);
    };
    let overview = site.overview();
    let _ = writeln!(out, "## What the site is\n\n{}\n", if overview.purpose.is_empty() { "Not described yet." } else { &overview.purpose });
    let _ = writeln!(
        out,
        "| Visits | Pages understood | Flows that work | Did not work | Unclear | Not tried yet | Need a login |\n| ---: | ---: | ---: | ---: | ---: | ---: | ---: |\n| {} | {} | {} | {} | {} | {} | {} |\n",
        overview.visits, overview.pages, overview.flows_worked, overview.flows_broken, overview.flows_unclear, overview.flows_untried, overview.needs_login
    );
    if !overview.journeys.is_empty() {
        out.push_str("Main journeys:\n\n");
        for j in &overview.journeys {
            let _ = writeln!(out, "- {}", cell(j));
        }
        out.push('\n');
    }
    let rules: Vec<&String> = overview.rules.iter().chain(&overview.beliefs).collect();
    if !rules.is_empty() {
        out.push_str("Rules the evidence shows:\n\n");
        for r in rules {
            let _ = writeln!(out, "- {}", cell(r));
        }
        out.push('\n');
    }

    let all = findings::of_project(store, project)?;
    let open: Vec<_> = all.iter().filter(|f| f.status == "open").collect();
    let _ = writeln!(out, "## Findings ({} open, {} triaged)\n", open.len(), all.len() - open.len());
    out.push_str("Evidence for a tester to confirm, not judged bugs.\n\n");
    if open.is_empty() {
        out.push_str("None open.\n\n");
    } else {
        out.push_str("| Severity | Finding | Page | Evidence | Next step |\n| :--- | :--- | :--- | :--- | :--- |\n");
        for f in &open {
            let _ = writeln!(out, "| {} | {} | {} | {} | {} |", f.severity, cell(&f.title), cell(&f.page), cell(&f.evidence), cell(&f.next_step));
        }
        out.push('\n');
    }

    let journeys = site.journeys();
    if !journeys.is_empty() {
        out.push_str("## Journeys\n\n| Journey | Steps | Result |\n| :--- | :--- | :--- |\n");
        for j in &journeys {
            let result = if j.verdict.is_empty() { "not run end to end yet".to_string() } else { j.verdict.replace('_', " ") };
            let _ = writeln!(out, "| {} | {} | {} |", cell(&j.goal), cell(&j.steps.join(" -> ")), result);
        }
        out.push('\n');
    }

    out.push_str("## Flows tried\n\n| Page | Flow | Kind | Result | Times |\n| :--- | :--- | :--- | :--- | ---: |\n");
    for f in site.flows().iter().filter(|f| f.times_done > 0) {
        let _ = writeln!(out, "| {} | {} | {} | {} | {} |", cell(&f.page), cell(&f.goal), f.intent, f.verdict.replace('_', " "), f.times_done);
    }
    out.push('\n');

    let visits = site.visits();
    if !visits.is_empty() {
        out.push_str("## Visits\n\n| Visit | Actions | Model calls | Model seconds |\n| ---: | ---: | ---: | ---: |\n");
        for v in &visits {
            let _ = writeln!(out, "| {} | {} | {} | {} |", v.run, v.actions, v.llm_calls, v.llm_seconds);
        }
    }
    Ok(out)
}
