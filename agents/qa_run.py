"""Runs the agents on a site's exploration data and turns the results into a QA report with a verdict."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from browser_use.agents.automation.runner import TestResult, run_suite
from browser_use.agents.bug_finder.agent import BugFinding, FunctionalBugAgent
from browser_use.agents.inference import Inference
from browser_use.agents.bug_finder.confirm import confirm_journey_checks, observations, requirement_gaps, revisit_findings, write_bug_reports
from browser_use.agents.journeys.runner import JourneyCheck, execution_report, run_journeys
from browser_use.agents.manual.agent import manual_cases_to_csv, manual_cases_to_markdown
from browser_use.agents.planning.planner import Requirement, build_test_plan, plan_to_markdown, refine_page_purposes, traceability_csv
from browser_use.knowledge.memory_graph import SiteMemory
from browser_use.agents.understanding.model import build_site_model, render_understanding

PASS, ISSUES, FAIL, INCONCLUSIVE = 'PASS', 'PASS WITH ISSUES', 'FAIL', 'INCONCLUSIVE'


class QAResult(BaseModel):
    url: str
    verdict: str
    reasons: list[str] = Field(default_factory=list)
    pages: list[str] = Field(default_factory=list)
    run_status: str = 'unknown'
    actions_tried: int = 0
    actions_verified: int = 0
    actions_unverified: int = 0
    tests_generated: int = 0
    test_results: list[TestResult] = Field(default_factory=list)
    test_run_error: str | None = None
    manual_observed: int = 0
    manual_suggested: int = 0
    findings: list[BugFinding] = Field(default_factory=list)
    not_covered: list[str] = Field(default_factory=list)
    leads: list[dict[str, str]] = Field(default_factory=list)
    journey_checks: list[JourneyCheck] = Field(default_factory=list)
    not_reproduced: list[BugFinding] = Field(default_factory=list)
    journeys_run: bool = False


def _not_covered(dataset: Any, has_login_profile: bool, run_status: str, unverified: int, suggested: int) -> list[str]:
    gaps = []
    if run_status != 'completed':
        gaps.append(f"Exploration ended as '{run_status}', so part of the site may not have been reached.")
    has_password_form = any(
        field.get('type') == 'password'
        for snapshot in dataset.snapshots.values()
        for form in snapshot.form_structures
        for field in form.get('fields') or []
    )
    if has_password_form and not has_login_profile:
        gaps.append('The site has a login form and no login was provided (--profile), so logged-in areas were not tested.')
    if unverified:
        gaps.append(f'{unverified} action(s) ran but their result could not be verified, so they got no automated test.')
    if suggested:
        gaps.append(f'{suggested} form check(s) were never run. They are in the manual test cases, labelled suggested.')
    gaps.append('Risky actions such as delete, buy and pay are blocked by design and were not exercised.')
    return gaps


def decide_verdict(result: QAResult) -> tuple[str, list[str]]:
    """Fails on evidence of a fault. Without enough testing to judge, it says so rather than passing."""
    failed = [t for t in result.test_results if t.status not in ('passed', 'skipped')]
    # A problem nobody has seen twice doesn't fail a site by itself, but still shows as an issue below
    high = [f for f in result.findings if f.severity in ('critical', 'high') and f.status in ('confirmed', 'intermittent')]
    if result.run_status != 'completed' and not result.pages:
        return INCONCLUSIVE, [f"Exploration did not produce usable data (status '{result.run_status}')."]
    if high:
        return FAIL, [f'{len(high)} confirmed bug(s) of high severity or above.']
    if result.test_run_error:
        return INCONCLUSIVE, [f'The automated tests could not run: {result.test_run_error[:200]}']
    if result.journeys_run and not result.journey_checks:
        return INCONCLUSIVE, ['No priority journey applied to the pages found, so no behaviour was checked. See test_execution.md.']
    if not result.test_results or len(result.pages) < 2:
        return INCONCLUSIVE, [f'Only {len(result.pages)} page(s) and {len(result.test_results)} automated test(s): too little to judge the site.']
    if failed:
        return ISSUES, [f'{len(failed)} of {len(result.test_results)} generated test(s) failed. Each may be a site bug or a test needing an update, so a person must check.']
    if result.findings:
        return ISSUES, [f'{len(result.findings)} finding(s) of lower severity or needing review.']
    return PASS, ['All automated tests passed and no problems were found in what was tested. See what was not covered.']


def run_qa(
    store: Any,
    domain: str,
    url: str,
    out: Path,
    test_env: dict[str, str],
    has_login_profile: bool,
    environment: str = 'production',
    requirements: list[Requirement] | None = None,
    llm: Any = None,
) -> QAResult:
    """Everything after exploration: generate and run tests, write manual cases, audit, find bugs."""
    out.mkdir(parents=True, exist_ok=True)
    try:
        dataset = store.export_observation_dataset(domain)
    except ValueError:  # exploration stored nothing for this site
        result = QAResult(url=url, verdict=INCONCLUSIVE, run_status='not run', not_covered=['The whole site: exploration stored no data.'])
        result.verdict, result.reasons = decide_verdict(result)
        (out / 'qa_report.md').write_text(render_report(result), encoding='utf-8')
        (out / 'qa_result.json').write_text(result.model_dump_json(indent=2), encoding='utf-8')
        return result
    website_id = dataset.website.id

    model = build_site_model(store, domain, out / 'site_model')
    if llm is not None:
        site_purpose = asyncio.run(refine_page_purposes(model, Inference(llm, out.parent.parent / 'llm_cache')))
        if site_purpose:
            (out / 'site_purpose.txt').write_text(site_purpose, encoding='utf-8')
    (out / 'site_understanding.md').write_text(render_understanding(model), encoding='utf-8')
    memory = SiteMemory(store.storage_dir, website_id, read_only=True)
    (out / 'site_knowledge.md').write_text(memory.report(), encoding='utf-8')
    memory.close()
    leads = model.query('SELECT kind, target, detail FROM leads')
    plan = build_test_plan(model, url, environment, requirements)
    (out / 'test_plan.md').write_text(plan_to_markdown(plan), encoding='utf-8')
    (out / 'test_plan.json').write_text(plan.model_dump_json(indent=2), encoding='utf-8')
    if requirements:
        (out / 'traceability.csv').write_text(traceability_csv(plan), encoding='utf-8', newline='')

    # Journeys add to carts and submit forms, so they only run where test data is acceptable
    journey_checks: list[JourneyCheck] = []
    confirmed_journey_bugs: list[BugFinding] = []
    journey_error = None
    # Negative checks that only open URLs change nothing, so they run on production too
    negative_env = {**test_env, **({'QA_READ_ONLY': '1'} if environment == 'production' else {})}
    try:
        tests_run: list[TestResult] = []
        specs = [('negative', negative_env)] if environment == 'production' else [('journeys', test_env), ('negative', negative_env), ('edge', test_env)]
        for name, spec_env in specs:
            checks, ran = run_journeys(model, out / 'playwright', url, spec_env, spec=name)
            journey_checks += checks
            tests_run += ran
            if not all(c.passed for c in checks):
                repeat, _ = run_journeys(model, out / 'playwright', url, spec_env, attempt=2, spec=name)
                confirmed_journey_bugs += confirm_journey_checks(checks, repeat)
            # Written after each group, so a later failure can't lose these results
            (out / 'test_execution.md').write_text(execution_report(journey_checks, tests_run), encoding='utf-8')
    except Exception as e:
        journey_error = f'{type(e).__name__}: {e}'
    model.close()

    latest = max(dataset.runs, key=lambda r: str(r.start_time), default=None)
    attempts = store.get_validation_attempts(run_id=latest.id) if latest else []
    outcomes = [a.get('outcome') for a in attempts]

    specs = store.get_automation_agent(website_id).generate_test_suite()
    test_results: list[TestResult] = []
    test_run_error = None
    try:
        test_results = run_suite(specs, out / 'playwright', url, env=test_env, store=store)
    except Exception as e:  # the rest of the report is still worth having
        test_run_error = f'{type(e).__name__}: {e}'

    cases = store.get_manual_testing_agent(website_id).generate_test_cases()
    (out / 'manual_test_cases.md').write_text(manual_cases_to_markdown(cases), encoding='utf-8')
    (out / 'manual_test_cases.csv').write_text(manual_cases_to_csv(cases), encoding='utf-8', newline='')
    audit = store.get_website_analyzer_agent(website_id).audit_website()
    (out / 'site_audit.json').write_text(audit.model_dump_json(indent=2), encoding='utf-8')
    findings, not_reproduced = revisit_findings(FunctionalBugAgent(website_id, store).find_bugs(test_results), out / 'playwright', url, test_env)
    findings = findings + confirmed_journey_bugs
    write_bug_reports(findings, out, url, environment)
    (out / 'bug_findings.json').write_text(json.dumps([f.model_dump() for f in findings], indent=2), encoding='utf-8')
    (out / 'observations.md').write_text(observations(leads, not_reproduced), encoding='utf-8')
    if requirements:
        (out / 'requirement_gaps.md').write_text(requirement_gaps(requirements, findings), encoding='utf-8')

    run_status = latest.status if latest else 'not run'
    observed = sum(c.source == 'observed' for c in cases)
    unverified = sum(o in ('executed_unverified', 'state_changed') for o in outcomes)
    result = QAResult(
        url=url,
        verdict=INCONCLUSIVE,
        pages=sorted({urlsplit(s.url_full).path or '/' for s in dataset.page_states}),
        run_status=run_status,
        actions_tried=len(outcomes),
        actions_verified=sum(o == 'outcome_supported' for o in outcomes),
        actions_unverified=unverified,
        tests_generated=len(specs),
        test_results=test_results,
        test_run_error=test_run_error,
        manual_observed=observed,
        manual_suggested=len(cases) - observed,
        findings=findings,
        not_covered=_not_covered(dataset, has_login_profile, run_status, unverified, len(cases) - observed),
        leads=leads,
        journey_checks=journey_checks,
        not_reproduced=not_reproduced,
        journeys_run=journey_error is None,
    )
    if environment == 'production':
        result.not_covered.append('Priority journeys, edge cases and negative tests that submit data were not run, because this is production. Use a test environment with a profile.')
    if journey_error:
        result.not_covered.append(f'Priority journeys could not run: {journey_error[:200]}')
    result.verdict, result.reasons = decide_verdict(result)
    (out / 'qa_report.md').write_text(render_report(result), encoding='utf-8')
    (out / 'qa_result.json').write_text(result.model_dump_json(indent=2), encoding='utf-8')
    return result


def render_report(r: QAResult) -> str:
    passed = sum(t.status == 'passed' for t in r.test_results)
    lines = [
        f'# QA report: {r.url}', '',
        f'## Verdict: {r.verdict}', *[f'- {reason}' for reason in r.reasons], '',
        '## What was tested',
        f'- Pages reached: {len(r.pages)}',
        f'- Actions tried in the latest run: {r.actions_tried} ({r.actions_verified} verified, {r.actions_unverified} unverified)',
        f'- Exploration status: {r.run_status}',
        f'- Automated tests: {r.tests_generated} generated, {len(r.test_results)} run, {passed} passed',
        f'- Manual test cases: {r.manual_observed} from observed behaviour, {r.manual_suggested} suggested and never run',
        f"- Journey checks: {sum(c.passed for c in r.journey_checks)} of {len(r.journey_checks)} passed" if r.journeys_run else '- Journey checks: not run', '',
        '## Findings',
    ]
    if not r.findings:
        lines.append('None in what was tested.')
    for f in r.findings:
        lines += [
            f'### {f.id} [{f.severity}] {f.title}',
            f'- Status: {f.status}. {f.reproduced}',
            f'- Type: {f.kind}',
            f"- Where: {', '.join(f.routes)}",
            f'- Seen: {f.occurrences} time(s)',
            f"- Evidence: {'; '.join(f.evidence)}", '',
        ]
    failed = [t for t in r.test_results if t.status not in ('passed', 'skipped')]
    if failed:
        lines += ['', '## Failed tests', 'A failure can be a site bug or a test that needs updating, so each needs a person to check.']
        lines += [f"- {t.title} ({t.file}): {(t.error or t.status).splitlines()[0][:200]}" for t in failed]
    if r.test_run_error:
        lines += ['', '## Test run problem', r.test_run_error[:500]]
    if r.not_reproduced:
        lines += ['', f'{len(r.not_reproduced)} suspected problem(s) did not return on a clean visit. See observations.md.']
    lines += ['', '## Not covered', *[f'- {gap}' for gap in r.not_covered]]
    if r.leads:
        lines += ['', '## Leads from analysis', 'Suspicions not yet tested, so they do not affect the verdict. See site_understanding.md.']
        lines += [f"- {lead['kind']} `{lead['target']}`: {lead['detail']}" for lead in r.leads]
    lines += ['', '## Pages reached', *[f'- {page}' for page in r.pages], '']
    return '\n'.join(lines)
