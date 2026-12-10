"""
The test cases as a person reads them, and their results when they have been run: one self-contained HTML file in the
layout of a test case specification and test report (ISO/IEC/IEEE 29119-3). Before a run every case shows "Not run", so the
same file is the agent's draft of the test cases; after a run it is the report.

Each case has an ID, title, feature, type, priority, preconditions, test data, numbered steps with what to expect, and what
it was drafted from. Each result adds the status, actual result, severity (by fixed rules, never the LLM), what was done
with the values typed, network and console evidence, a screenshot, duration and attempt.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment

from qa_agents.functional.cases import ACCESS, API, BEHAVIOUR, COMPONENT, CONFIRMABLE, DATA, FEATURE, PAGE, VALIDATION, WORKFLOW, TestCase
from qa_agents.functional.triage import triage

TYPES = {PAGE: 'Smoke', WORKFLOW: 'End-to-end', FEATURE: 'Functional', VALIDATION: 'Negative', ACCESS: 'Access control', DATA: 'Data integrity',
         API: 'API contract', COMPONENT: 'UI component', BEHAVIOUR: 'Behaviour'}
PRIORITY = {PAGE: 'High', WORKFLOW: 'High', ACCESS: 'High', API: 'High', FEATURE: 'Medium', VALIDATION: 'Medium', DATA: 'Medium',
            COMPONENT: 'Low', BEHAVIOUR: 'Low'}
NOT_RUN_YET = 'not run yet'


def severity(result: Any) -> str:
    """By rules, as the design fixed: what breaks the site or lets anyone in is critical, a wrong value accepted or a broken page
    high, a list or behaviour that is wrong medium. Only failures have one."""
    if result is None or result.status != 'failed':
        return ''
    if 'HTTP 5' in result.actual or 'the site broke' in result.actual or result.kind == ACCESS:
        return 'Critical'
    if result.kind in (VALIDATION, PAGE, WORKFLOW, FEATURE, API, DATA):
        return 'High'
    return 'Medium'


def _action(step: dict[str, Any]) -> str:
    """A step as a person does it, from the kind of control: type into a field, choose in a list, open a link, click the rest."""
    tag = str(step.get('component') or '').split(':')[1] if str(step.get('component') or '').count(':') > 1 else ''
    name = step.get('name') or 'the control'
    return {'input': f'Enter {name}', 'textarea': f'Enter {name}', 'select': f'Choose an option in {name}', 'a': f'Open "{name}"'}.get(tag, f'Click "{name}"')


def draft(case: TestCase, flows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The case as a test case specification: what must be true first, the steps with what each should lead to, and the data."""
    if not case.flows:
        steps = [{'action': f'Open {case.url}', 'expected': case.expected}]
    else:
        steps = []
        for number, flow_id in enumerate(case.flows):
            flow = flows.get(flow_id) or {'goal': flow_id, 'steps': []}
            last = number == len(case.flows) - 1
            for i, step in enumerate(flow['steps']):
                done = i == len(flow['steps']) - 1
                steps.append({'action': _action(step), 'expected': (case.expected if last else f"{flow['goal']}: it works") if done else ''})
    setup = [flows.get(f, {}).get('goal', f) for f in case.flows[:-1]]
    if case.oracle.get('repeat_answers'):
        setup = setup[:-1]  # the flow done twice is the test, not its setup
    preconditions = [*(['A new browser: nothing signed in or stored'] if case.fresh_session else ['The site is open in a browser']),
                     *(f'Done first: {goal}' for goal in setup)]
    data = 'A new test account and values for anything that creates; the test account and its password for signing in; values the site accepted before for the rest'
    return {'steps': steps, 'preconditions': preconditions, 'data': data if any(s['action'].startswith('Enter') for s in steps) else 'None',
            'feature': ', '.join(dict.fromkeys(case.pages)) or '/', 'type': TYPES.get(case.kind, case.kind), 'priority': PRIORITY.get(case.kind, 'Medium')}


TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Test report: {{ site }}</title>
<style>
:root { --ink: #1d2433; --muted: #5b6475; --line: #d9dee7; --soft: #f4f6fa; --head: #24324a;
        --pass: #1f7a3f; --fail: #b42318; --block: #9a5b00; --skip: #5b6475; --inc: #6941c6; }
* { box-sizing: border-box; }
body { margin: 0; font: 14px/1.5 "Segoe UI", Roboto, Arial, sans-serif; color: var(--ink); background: #fff; }
.wrap { max-width: 1100px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 22px; margin: 0 0 4px; } h2 { font-size: 17px; margin: 28px 0 10px; border-bottom: 2px solid var(--head); padding-bottom: 4px; }
.meta { color: var(--muted); margin-bottom: 16px; }
table { width: 100%; border-collapse: collapse; margin: 6px 0 12px; }
th, td { border: 1px solid var(--line); padding: 6px 8px; text-align: left; vertical-align: top; }
th { background: var(--soft); font-weight: 600; white-space: nowrap; }
.kv th { width: 170px; }
.tiles { display: flex; flex-wrap: wrap; gap: 10px; margin: 10px 0 4px; }
.tile { border: 1px solid var(--line); border-radius: 6px; padding: 8px 14px; min-width: 110px; }
.tile b { display: block; font-size: 20px; }
.status { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; color: #fff; background: var(--skip); text-transform: uppercase; }
.passed { background: var(--pass); } .failed { background: var(--fail); } .blocked { background: var(--block); } .inconclusive { background: var(--inc); }
.case { border: 1px solid var(--line); border-radius: 8px; margin: 14px 0; page-break-inside: avoid; }
.case > header { display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: center; padding: 8px 12px; background: var(--soft); border-bottom: 1px solid var(--line); border-radius: 8px 8px 0 0; }
.case > header .id { font-family: Consolas, monospace; color: var(--muted); }
.case > header .title { font-weight: 600; flex: 1 1 320px; }
.case .body { padding: 8px 12px 4px; }
.evidence { font-family: Consolas, monospace; font-size: 12px; white-space: pre-wrap; word-break: break-all; }
img.shot { max-width: 100%; border: 1px solid var(--line); margin: 6px 0; }
.toc td:first-child { font-family: Consolas, monospace; white-space: nowrap; }
.sev { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; color: #fff; text-transform: capitalize; background: var(--skip); }
.sev.critical { background: #7a0916; } .sev.high { background: var(--fail); } .sev.medium { background: var(--block); } .sev.low { background: var(--skip); }
@media print { .case { border-color: #999; } a { color: inherit; } }
</style></head><body><div class="wrap">
<h1>{{ 'Test report' if executed else 'Test case specification' }}: {{ site }}</h1>
<div class="meta">Environment: {{ url }} &middot; Knowledge version {{ knowledge_version }} &middot; {{ generated }}{% if feature %} &middot; Feature: {{ feature }}{% endif %}</div>

<h2>1. Summary</h2>
<div class="tiles">
<div class="tile">Test cases<b>{{ rows|length }}</b></div>
{% for status, count in counts %}<div class="tile"><span class="status {{ status|replace(' ', '') }}">{{ status }}</span><b>{{ count }}</b></div>{% endfor %}
{% if executed %}<div class="tile">Pass rate<b>{{ pass_rate }}</b></div>{% endif %}
</div>
<table><thead><tr><th>Test type</th><th>Cases</th>{% for status, _ in counts %}<th>{{ status|capitalize }}</th>{% endfor %}</tr></thead><tbody>
{% for type, row in by_type %}<tr><td>{{ type }}</td><td>{{ row.total }}</td>{% for status, _ in counts %}<td>{{ row[status] or '' }}</td>{% endfor %}</tr>{% endfor %}
</tbody></table>
{% if executed %}<p>Failures are bugs only where the expectation rests on observed evidence or on what every site must do; <b>inconclusive</b> means there was not enough evidence either way, and <b>blocked</b> that setup or the environment failed, so neither is a bug.</p>{% endif %}

{% if executed %}<h2>2. Bugs found</h2>
{% if bugs %}<p>{{ failed_cases }} failed test cases come down to <b>{{ bugs|length }}</b> bugs, one per cause: one fault can fail many cases.</p>
<table class="toc"><thead><tr><th>ID</th><th>Severity</th><th>Bug</th><th>Where</th><th>Cases</th><th>Status</th></tr></thead><tbody>
{% for b in bugs %}<tr><td><a href="#{{ b.id }}">{{ b.id }}</a></td><td><span class="sev {{ b.severity }}">{{ b.severity }}</span></td><td>{{ b.title }}</td>
<td>{{ b.routes|join(', ') }}</td><td>{{ b.occurrences }}</td><td>{{ b.status }}{% if b.reproduced %} ({{ b.reproduced }}){% endif %}</td></tr>{% endfor %}
</tbody></table>
{% for b in bugs %}<section class="case" id="{{ b.id }}">
<header><span class="id">{{ b.id }}</span><span class="title">{{ b.title }}</span><span class="sev {{ b.severity }}">{{ b.severity }}</span></header>
<div class="body"><table class="kv">
<tr><th>Status</th><td>{{ b.status }}{% if b.reproduced %}, reproduced {{ b.reproduced }}{% endif %}</td></tr>
<tr><th>Where</th><td>{{ b.routes|join(', ') }}</td></tr>
<tr><th>Failed test cases</th><td>{% for c in b.cases %}<a href="#{{ c }}">{{ number_of[c] }}</a>{% if not loop.last %}, {% endif %}{% endfor %}</td></tr>
<tr><th>Steps to reproduce</th><td>{% for s in b.steps %}{{ loop.index }}. {{ s }}{% if not loop.last %}<br>{% endif %}{% endfor %}</td></tr>
<tr><th>Expected</th><td>{{ b.expected }}</td></tr>
<tr><th>Actual</th><td>{{ b.actual }}</td></tr>
<tr><th>Evidence</th><td class="evidence">{{ (b.evidence + b.network)|join('\n') }}</td></tr>
</table>{% if shots[b.id] %}<img class="shot" src="{{ shots[b.id] }}" alt="{{ b.id }}">{% endif %}</div></section>{% endfor %}
{% else %}<p>No bugs: no test case failed.</p>{% endif %}{% endif %}

<h2>{{ 3 if executed else 2 }}. Test cases</h2>
<table class="toc"><thead><tr><th>ID</th><th>Title</th><th>Type</th><th>Priority</th><th>Status</th><th>Severity</th>{% if executed %}<th>Bug</th>{% endif %}</tr></thead><tbody>
{% for r in rows %}<tr><td><a href="#{{ r.case.id }}">TC-{{ r.number }}</a></td><td>{{ r.case.title }}</td><td>{{ r.spec.type }}</td><td>{{ r.spec.priority }}</td>
<td><span class="status {{ r.status|replace(' ', '') }}">{{ r.status }}</span></td><td>{{ r.severity }}</td>{% if executed %}<td>{% for b in r.bugs %}<a href="#{{ b }}">{{ b }}</a> {% endfor %}</td>{% endif %}</tr>{% endfor %}
</tbody></table>

<h2>{{ 4 if executed else 3 }}. Test case details{% if executed %} and results{% endif %}</h2>
{% for r in rows %}<section class="case" id="{{ r.case.id }}">
<header><span class="id">TC-{{ r.number }} &middot; {{ r.case.id }}</span><span class="title">{{ r.case.title }}</span>
<span class="status {{ r.status|replace(' ', '') }}">{{ r.status }}</span>{% if r.severity %}<span>Severity: <b>{{ r.severity }}</b></span>{% endif %}</header>
<div class="body">
<table class="kv">
<tr><th>Feature / page</th><td>{{ r.spec.feature }}</td></tr>
<tr><th>Type &middot; priority</th><td>{{ r.spec.type }} &middot; {{ r.spec.priority }}</td></tr>
<tr><th>Preconditions</th><td>{% for p in r.spec.preconditions %}{{ p }}{% if not loop.last %}<br>{% endif %}{% endfor %}</td></tr>
<tr><th>Test data</th><td>{{ r.spec.data }}</td></tr>
<tr><th>Expected result</th><td>{{ r.case.expected }}</td></tr>
<tr><th>Drafted from</th><td>{{ r.case.evidence|join(', ') or 'what every site must do' }}{% if r.case.weight != confirmable %} (seen once or inferred: a failure is for review){% endif %}</td></tr>
</table>
<table><thead><tr><th>#</th><th>Step</th><th>Expected</th></tr></thead><tbody>
{% for s in r.spec.steps %}<tr><td>{{ loop.index }}</td><td>{{ s.action }}</td><td>{{ s.expected }}</td></tr>{% endfor %}
</tbody></table>
{% if r.result %}<table class="kv">
<tr><th>Actual result</th><td>{{ r.result.actual }}</td></tr>
<tr><th>Performed</th><td>{% for s in r.result.steps %}{{ loop.index }}. {{ s }}{% if not loop.last %}<br>{% endif %}{% endfor %}</td></tr>
<tr><th>Run</th><td>{{ r.result.seconds }} s &middot; session {{ r.result.session }} &middot; attempt {{ r.result.attempt }}</td></tr>
{% if r.result.network %}<tr><th>Network</th><td class="evidence">{{ r.result.network|join('\n') }}</td></tr>{% endif %}
{% if r.result.console %}<tr><th>Console and failed requests</th><td class="evidence">{{ r.result.console|join('\n') }}</td></tr>{% endif %}
</table>
{% if r.shot %}<img class="shot" src="{{ r.shot }}" alt="The page after the last step of {{ r.case.id }}">{% endif %}{% endif %}
</div></section>{% endfor %}
</div></body></html>
"""

ORDER = ['passed', 'failed', 'blocked', 'not run', 'inconclusive', NOT_RUN_YET]


def write_report(
    cases: list[TestCase], package: Any, path: Path, url: str, results: list[Any] | None = None, feature: str = '', bugs: list[Any] | None = None
) -> Path:
    """Writes the specification, with results where cases have run, to path. Screenshots are linked relative to it."""
    flows = {f['id']: f for f in package.read('behaviour/flows.json')}
    by_id = {r.case_id: r for r in results or []}
    rows = []
    for number, case in enumerate(cases, 1):
        result = by_id.get(case.id)
        shot = os.path.relpath(result.screenshot, path.parent).replace(os.sep, '/') if result and result.screenshot else ''
        rows.append(
            {
                'number': f'{number:03d}',
                'case': case,
                'spec': draft(case, flows),
                'result': result,
                'status': result.status if result else NOT_RUN_YET,
                'severity': severity(result),
                'shot': shot,
            }
        )
    counts = [(s, sum(r['status'] == s for r in rows)) for s in ORDER if any(r['status'] == s for r in rows)]
    by_type: dict[str, dict[str, int]] = {}
    for r in rows:
        row = by_type.setdefault(r['spec']['type'], {'total': 0})
        row['total'] += 1
        row[r['status']] = row.get(r['status'], 0) + 1
    bugs = bugs if bugs is not None else triage(results, cases) if results else []  # confirmed bugs when the caller re-ran them
    bugs_of: dict[str, list[str]] = {}
    for bug in bugs:
        for case_id in bug.cases:
            bugs_of.setdefault(case_id, []).append(bug.id)
    for r in rows:
        r['bugs'] = bugs_of.get(r['case'].id, [])
    shots = {b.id: os.path.relpath(b.screenshot, path.parent).replace(os.sep, '/') if b.screenshot else '' for b in bugs}
    judged = [r for r in rows if r['status'] in ('passed', 'failed')]
    html = (
        Environment(autoescape=True)
        .from_string(TEMPLATE)
        .render(
            site=package.manifest['website'],
            url=url,
            knowledge_version=package.manifest['knowledge_version'],
            generated=datetime.now().strftime('%d %b %Y %H:%M'),
            feature=feature,
            executed=bool(results),
            rows=rows,
            counts=counts,
            by_type=sorted(by_type.items()),
            confirmable=CONFIRMABLE,
            bugs=bugs,
            shots=shots,
            number_of={r['case'].id: f"TC-{r['number']}" for r in rows},
            failed_cases=sum(r['status'] == 'failed' for r in rows),
            pass_rate=f"{round(100 * sum(r['status'] == 'passed' for r in judged) / len(judged))}%" if judged else 'n/a',
        )
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding='utf-8')
    return path
