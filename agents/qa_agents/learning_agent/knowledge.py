"""
The website knowledge package: what the learning agent knows about a site, in one shape other agents can read without a
browser and without this agent's tables. SQLite (site_memory.db) stays the source of truth; the package is exported from it
after every visit.

Every piece of knowledge is a claim with the evidence behind it. Its status says where it came from, never what an LLM
felt about it: observed (the site did it), inferred (the LLM read it from what the site showed), unverified (seen once, or
needing a check not yet run), contradicted (evidence against outweighs evidence for), stale (not seen for STALE_AFTER visits).
Confidence comes from how often it held and how often it didn't.

    package = KnowledgePackage(export(memory, site_dir / 'website_knowledge'))
    package.workflow('book')  # its steps, what each needs, and the evidence
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from qa_agents.knowledge.memory_graph import COMPONENT, LEADS_TO, LINKS_TO, NO_EFFECT, PAGE, REVEALS, confidence
from qa_agents.learning_agent.understanding.dependencies import INVALIDATES, USES_DATA
from qa_agents.learning_agent.understanding.operations import operations

SCHEMA_VERSION = 1
STALE_AFTER = 3  # visits without seeing a claim before it counts as stale
OBSERVED, INFERRED, UNVERIFIED, CONTRADICTED, STALE = 'observed', 'inferred', 'unverified', 'contradicted', 'stale'
EFFECTS = (LEADS_TO, REVEALS, NO_EFFECT)
HIDDEN = '***'


def _claim(memory: Any, kind: str, subject: str, claim: str, status: str, evidence: list[str], first: int, last: int,
           support: int = 1, contradict: int = 0) -> dict[str, Any]:
    if status != CONTRADICTED and support and contradict >= support:
        status = CONTRADICTED
    elif status in (OBSERVED, INFERRED, UNVERIFIED) and last and memory.run - last >= STALE_AFTER:
        status = STALE
    return {
        'id': hashlib.sha256(f'{kind}|{subject}|{claim}'.encode()).hexdigest()[:12], 'type': kind, 'subject': subject, 'claim': claim,
        'status': status, 'confidence': round(confidence(support, contradict), 2), 'support': support, 'contradict': contradict,
        'evidence': evidence, 'first_visit': first, 'last_visit': last,
    }


def _rows(memory: Any, sql: str, *args: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in memory.db.execute(sql, (memory.website, *args))]


def _has(memory: Any, table: str) -> bool:
    return memory.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def _observations_by_flow(memory: Any) -> dict[str, list[dict[str, Any]]]:
    by_flow: dict[str, list[dict[str, Any]]] = {}
    for row in _rows(memory, 'SELECT id, flow, run, verdict FROM observations WHERE website = ? ORDER BY id'):
        by_flow.setdefault(row['flow'], []).append(row)
    return by_flow


def claims(memory: Any) -> list[dict[str, Any]]:
    """Every claim about the site, built from the agent's own tables."""
    names = {r['id']: r['name'] for r in _rows(memory, 'SELECT id, name FROM nodes WHERE website = ?')}
    flows = {f.id: f for f in memory.flows()}
    goal = lambda flow_id: flows[flow_id].goal[:80] if flow_id in flows else flow_id
    seen = _observations_by_flow(memory)
    found: list[dict[str, Any]] = []

    for row in _rows(memory, "SELECT page, purpose, run, support, doubts FROM page_meanings WHERE website = ? AND purpose != ''"):
        evidence = [f'flow:{f.id}' for f in flows.values() if f.page == row['page'] and f.verdict]
        found.append(_claim(memory, 'page_purpose', f"page:{row['page']}", row['purpose'], INFERRED, evidence, row['run'], row['run'], row['support'] + 1, row['doubts']))

    for row in _rows(memory, f"SELECT * FROM edges WHERE website = ? AND relation IN ({','.join('?' * len(EFFECTS))}) AND src LIKE '{COMPONENT}:%'", *EFFECTS):
        what = {LEADS_TO: 'leads to', REVEALS: 'reveals', NO_EFFECT: 'has no visible effect on'}[row['relation']]
        status = OBSERVED if row['support'] > 1 else UNVERIFIED
        found.append(_claim(memory, 'interaction', row['src'], f"{names.get(row['src'], row['src'])} {what} {names.get(row['dst'], row['dst'])}",
                            status, [f"edge:{row['src']}|{row['relation']}|{row['dst']}"], row['first_run'], row['last_run'], row['support'], row['contradict']))

    for flow in flows.values():
        if flow.verdict in ('worked', 'did_not_work'):
            runs = seen.get(flow.id, [])
            held = sum(o['verdict'] == flow.verdict for o in runs)
            found.append(_claim(memory, 'flow_outcome', f'flow:{flow.id}', f"{flow.goal[:80]}: {flow.verdict.replace('_', ' ')}",
                                OBSERVED if held > 1 else UNVERIFIED, [f"observation:{o['id']}" for o in runs[-5:]],
                                runs[0]['run'] if runs else flow.last_run, flow.last_run, max(held, 1), len(runs) - held))

    for row in _rows(memory, 'SELECT * FROM field_rules WHERE website = ?'):
        rule = f"{row['rule']} {row['value']}".strip()
        found.append(_claim(memory, 'validation_rule', row['field'], f"{names.get(row['field'], row['field'])} in {names.get(row['form'], row['form'])}: {rule}",
                            OBSERVED, [f"message:{row['source']}"] if row['source'] else [], 0, 0, row['support']))

    for row in _rows(memory, "SELECT flow, requires, produces, held, failed FROM flow_state WHERE website = ? AND requires != '[]'"):
        status = OBSERVED if memory.state.of(row['flow']).confirmed else UNVERIFIED
        # What the flow itself leaves behind goes with the claim: a sign-in "needing" the session it makes is no need at all
        produces = [f'produces:{fact}' for fact in json.loads(row['produces'] or '[]')]
        found.append(_claim(memory, 'state_need', f"flow:{row['flow']}", f"{goal(row['flow'])} needs {', '.join(json.loads(row['requires']))}",
                            status, [*(f"observation:{o['id']}" for o in seen.get(row['flow'], [])[-5:]), *produces], 0, flows[row['flow']].last_run if row['flow'] in flows else 0,
                            max(row['held'], 1), row['failed'] if row['held'] else 0))

    for row in _rows(memory, 'SELECT * FROM edges WHERE website = ? AND relation IN (?, ?)', USES_DATA, INVALIDATES):
        src, dst = row['src'].removeprefix('flow:'), row['dst'].removeprefix('flow:')
        what = 'uses data made by' if row['relation'] == USES_DATA else 'makes unusable the data made by'
        props = json.loads(row['props'])
        found.append(_claim(memory, 'data_dependency', row['src'], f'{goal(src)} {what} {goal(dst)}', OBSERVED if row['support'] > 1 else UNVERIFIED,
                            [f"edge:{row['src']}|{row['relation']}|{row['dst']}", *(f'field:{f}' for f in props.get('fields') or {})],
                            row['first_run'], row['last_run'], row['support'], row['contradict']))

    for journey in memory.journeys.all():
        path = ' -> '.join(goal(s)[:40] for s in journey.steps)
        status = OBSERVED if journey.verdict == 'worked' else CONTRADICTED if journey.verdict == 'did_not_work' else UNVERIFIED
        found.append(_claim(memory, 'workflow', f'journey:{journey.id}', path, status, [f'flow:{s}' for s in journey.steps], journey.last_run, journey.last_run))

    # A business rule is a claim only when the site showed it: validation rules, state needs and data dependencies above. What an
    # LLM made of one result is not kept; on a real site most of those were false

    for endpoint in memory.api.endpoints():
        what = f"{endpoint['method']} {endpoint['route']} answers {', '.join(sorted(endpoint['statuses']))}"
        found.append(_claim(memory, 'api_endpoint', f"api:{endpoint['method']} {endpoint['route']}", what, OBSERVED if endpoint['seen'] > 1 else UNVERIFIED,
                            [f'called_by:{c}' for c in endpoint['called_by']], endpoint['first_run'], endpoint['last_run'], endpoint['seen']))
    for entity in memory.api.entities():
        refs = f"; points at {', '.join(sorted(set(entity['refs'].values())))}" if entity['refs'] else ''
        found.append(_claim(memory, 'entity', f"entity:{entity['name']}", f"{entity['name']} has {', '.join(entity['fields'])}{refs}",
                            OBSERVED if entity['seen'] > 1 else UNVERIFIED, [f'api:{e}' for e in entity['endpoints']], entity['first_run'], entity['last_run'], entity['seen']))

    for widget in memory.widgets.all():
        members = f": {', '.join(widget['members'][:8])}" if widget['members'] else ''
        found.append(_claim(memory, 'component_type', f"page:{widget['page']}", f"{widget['page']} has {widget['kind']} {widget['name']!r}{members}",
                            OBSERVED if widget['seen'] > 1 else UNVERIFIED, [f"page:{widget['page']}"], widget['first_run'], widget['last_run'], widget['seen']))
    for row in _rows(memory, "SELECT * FROM data_checks WHERE website = ? AND kind = 'reload'"):
        found.append(_claim(memory, 'behaviour', f"flow:{row['flow']}", f"After {goal(row['flow'])}: {row['detail']}", OBSERVED, [f"flow:{row['flow']}"], row['run'], row['run']))
    for row in _rows(memory, "SELECT flow, run FROM experiments WHERE website = ? AND kind = 'repeat'"):
        replies = list(memory.observations._rows('AND flow = ? AND run = ?', (row['flow'], row['run'])))[-2:]
        said = lambda o: (o['reply'][0] if o['reply'] else o['verdict'] or 'nothing')[:80]
        if len(replies) == 2:
            found.append(_claim(memory, 'behaviour', f"flow:{row['flow']}", f'Doing {goal(row["flow"])} twice in a row: first "{said(replies[0])}", then "{said(replies[1])}"',
                                OBSERVED, [f"observation:{o['id']}" for o in replies], row['run'], row['run']))

    for row in _rows(memory, 'SELECT * FROM data_checks WHERE website = ? AND passed = 0'):
        found.append(_claim(memory, 'unexpected_outcome', f"flow:{row['flow']}", row['detail'], OBSERVED, [f"flow:{row['flow']}"], row['run'], row['run']))
    return found


def _hide_passwords(memory: Any, values: dict[str, Any]) -> dict[str, Any]:
    """Passwords stay in the agent's own memory only."""
    is_password = lambda field: field == 'password' or ((memory.node(field) or {}).get('props') or {}).get('type') == 'password'
    return {field: HIDDEN if is_password(field) else value for field, value in values.items()}


def export(memory: Any, out: Path) -> Path:
    """Writes the package for this site to out and returns it. Safe to run after every visit: each run replaces the last."""
    out = Path(out)
    nodes = _rows(memory, 'SELECT id, type, name, props, first_run, last_run, times_seen FROM nodes WHERE website = ?')
    props = {n['id']: json.loads(n['props']) for n in nodes}
    edges = _rows(memory, 'SELECT src, relation, dst, support, contradict, first_run, last_run FROM edges WHERE website = ?')
    meanings = {r['page']: r for r in _rows(memory, 'SELECT * FROM page_meanings WHERE website = ?')}
    template_of = {page: n for n, pages in enumerate(memory.templates.groups()) for page in pages}
    pages_of: dict[str, list[str]] = {}
    for e in edges:
        if e['relation'] == 'CONTAINS':
            pages_of.setdefault(e['dst'], []).append(e['src'].removeprefix(f'{PAGE}:'))
    every = claims(memory)
    state = {r['flow']: (json.loads(r['requires'] or '[]'), json.loads(r['produces'] or '[]'))
             for r in _rows(memory, 'SELECT flow, requires, produces FROM flow_state WHERE website = ?')} if _has(memory, 'flow_state') else {}
    usage = {r['run']: r for r in _rows(memory, 'SELECT run, COUNT(*) AS calls, SUM(seconds) AS seconds, '
                                               'SUM(COALESCE(prompt_tokens, 0) + COALESCE(answer_tokens, 0)) AS tokens FROM llm_usage WHERE website = ? GROUP BY run')}

    files: dict[str, Any] = {
        'website_profile.json': {'website': memory.website, **(memory.overview() or {})},
        'structure/routes.json': [{'route': n['id'].removeprefix(f'{PAGE}:'), 'url': props[n['id']].get('url'), 'opened': bool(props[n['id']].get('opened')),
                                   'blocked': bool(props[n['id']].get('blocked')), 'first_visit': n['first_run'], 'last_visit': n['last_run']}
                                  for n in nodes if n['type'] == PAGE],
        'structure/pages.json': [{'route': page, 'purpose': m['purpose'], 'confidence': memory.meaning_confidence(f'http://x{page}'),
                                  'template': template_of.get(page), 'entities': memory.entities.on(f'http://x{page}')}
                                 for page, m in meanings.items()],
        'structure/navigation_graph.json': [e for e in edges if e['relation'] in (LINKS_TO, LEADS_TO) and e['dst'].startswith(f'{PAGE}:')],
        'structure/page_templates.json': memory.templates.groups(),
        'components/widgets.json': memory.widgets.all(),
        'components/component_inventory.json': [
            {'id': n['id'], 'name': n['name'], 'tag': n['id'].split(':')[1] if n['id'].count(':') > 1 else '', 'type': props[n['id']].get('type'),
             'form': n['id'].split('@', 1)[1] if '@' in n['id'] else None, 'pages': pages_of.get(n['id'], []),
             'tried': props[n['id']].get('tried', 0), 'blocked': bool(props[n['id']].get('blocked')), 'locators': memory.ranked_locators(n['id'])[:3],
             'first_visit': n['first_run'], 'last_visit': n['last_run']}
            for n in nodes if n['type'] == COMPONENT],
        'behaviour/interactions.json': [c for c in every if c['type'] in ('interaction', 'flow_outcome')],
        # Only whether the address it was learned at carried a query: the address may hold a token or an email
        'behaviour/flows.json': [{'id': f.id, 'page': f.page, 'query': bool(urlsplit(f.url).query), 'goal': f.goal, 'intent': f.intent, 'source': f.source, 'verdict': f.verdict,
                                  'importance': f.importance, 'status': f.status, 'last_result': f.last_result, 'times_done': f.times_done,
                                  'requires': state.get(f.id, ([], []))[0], 'produces': state.get(f.id, ([], []))[1],
                                  'steps': [{'component': s.get('component'), 'name': s.get('name'), **({'action': s['action']} if s.get('action') else {})} for s in f.steps],
                                  'last_visit': f.last_run}  # how a control was used, like a drag, is part of what a test checks
                                 for f in memory.flows()],
        'behaviour/data_checks.json': _rows(memory, 'SELECT flow, kind, passed, detail, run FROM data_checks WHERE website = ?') if _has(memory, 'data_checks') else [],
        'behaviour/surprises.json': _rows(memory, 'SELECT run, component, expected, actual FROM surprises WHERE website = ? ORDER BY run DESC LIMIT 200'),
        'behaviour/workflows.json': [{'id': j.id, 'goal': j.goal, 'steps': j.steps, 'verdict': j.verdict, 'failed_at': j.failed_at, 'times_run': j.times_run, 'last_visit': j.last_run}
                                     for j in memory.journeys.all()],
        'behaviour/operations.json': operations(memory),
        'behaviour/state_transitions.json': [c for c in every if c['type'] == 'state_need'],
        'behaviour/experiments.json': [c for c in every if c['type'] == 'behaviour'],
        'application_data/dependencies.json': [c for c in every if c['type'] == 'data_dependency'],
        'application_data/api_catalog.json': memory.api.endpoints(),
        'application_data/entities.json': {'from_api': memory.api.entities(), 'from_pages': memory.entities.summary()},
        'application_data/validation_rules.json': [c for c in every if c['type'] == 'validation_rule'],
        'application_data/test_data.json': [{**r, 'vals': _hide_passwords(memory, json.loads(r['vals']))}
                                            for r in _rows(memory, 'SELECT id, flow, form, run, live, vals FROM test_data WHERE website = ?')],
        'application_data/data_flow.json': memory.observations.data_flow(),
        'business_knowledge/business_rules.json': [c for c in every if c['type'] == 'business_rule'],
        'evidence/observations.json': [{**{k: v for k, v in o.items() if k != 'website'}, 'typed': _hide_passwords(memory, o['typed'])}
                                       for o in memory.observations._rows()],
        'intelligence/claims.json': every,
        'intelligence/corrections.json': memory.corrections.all(),  # what a person said about findings, and so about flows
        'quality/pages.json': memory.quality.latest(),  # accessibility, speed and looks per kind of page
        # Each visit: when, how many actions, what it added, and what the LLM cost. For a screen that shows learning over time
        'history/visits.json': [{**r, 'llm_calls': usage.get(r['run'], {}).get('calls', 0), 'llm_seconds': round(usage.get(r['run'], {}).get('seconds') or 0, 1),
                                 'llm_tokens': usage.get(r['run'], {}).get('tokens') or 0}
                                for r in _rows(memory, 'SELECT run, started, ended, actions, new_nodes, new_edges, surprises FROM runs WHERE website = ? ORDER BY run')],
        'intelligence/coverage.json': {**memory.coverage(), 'claims_by_status': {s: sum(c['status'] == s for c in every) for s in (OBSERVED, INFERRED, UNVERIFIED, CONTRADICTED, STALE)}},
        'intelligence/knowledge_gaps.json': {**memory.gaps(), 'unverified_claims': [c['id'] for c in every if c['status'] == UNVERIFIED],
                                            'coverage_gaps': memory.coverage_gaps() if hasattr(memory, 'coverage_gaps') else []},
    }
    for name, data in files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1, default=str), encoding='utf-8')
    manifest = {'schema_version': SCHEMA_VERSION, 'website': memory.website, 'knowledge_version': memory.run,
                'exported_at': datetime.now(UTC).isoformat(), 'files': sorted(files),
                'counts': {name: len(data) for name, data in files.items() if isinstance(data, list)}}
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    return out


class KnowledgePackage:
    """Read-only answers from an exported package, for agents that never open the browser or the agent's database."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.manifest = self._load('manifest.json')

    def _load(self, name: str) -> Any:
        return json.loads((self.path / name).read_text(encoding='utf-8'))

    def read(self, name: str) -> Any:
        """One file of the package, by its name in the manifest, like 'behaviour/flows.json'."""
        return self._load(name)

    def pages(self) -> list[dict[str, Any]]:
        return self._load('structure/pages.json')

    def components(self, page: str | None = None) -> list[dict[str, Any]]:
        every = self._load('components/component_inventory.json')
        return [c for c in every if page is None or page in c['pages']]

    def claims(self, kind: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        return [c for c in self._load('intelligence/claims.json') if (kind is None or c['type'] == kind) and (status is None or c['status'] == status)]

    def evidence(self, claim_id: str) -> list[dict[str, Any]]:
        """The observations behind a claim, directly or through the flows it names."""
        claim = next(c for c in self.claims() if c['id'] == claim_id)
        observations = self._load('evidence/observations.json')
        ids = {int(e.split(':')[1]) for e in claim['evidence'] if e.startswith('observation:')}
        flows = {e.split(':', 1)[1] for e in claim['evidence'] if e.startswith('flow:')} | ({claim['subject'].split(':', 1)[1]} if claim['subject'].startswith('flow:') else set())
        return [o for o in observations if o['id'] in ids or o['flow'] in flows]

    def workflow(self, words: str) -> dict[str, Any] | None:
        """The first workflow whose goal or steps mention the words: its steps in order, what each step needs, and its evidence."""
        flows = {f['id']: f for f in self._load('behaviour/flows.json')}
        dependencies = self._load('application_data/dependencies.json') + self._load('behaviour/state_transitions.json')
        for journey in self._load('behaviour/workflows.json'):
            goals = [flows.get(s, {}).get('goal', s) for s in journey['steps']]
            if words.lower() in ' '.join([journey['goal'], *goals]).lower():
                steps = [{'flow': s, 'goal': flows.get(s, {}).get('goal', s), 'page': flows.get(s, {}).get('page'),
                          'needs': [d['claim'] for d in dependencies if d['subject'] == f'flow:{s}' and d['status'] != CONTRADICTED]}
                         for s in journey['steps']]
                return {**journey, 'steps': steps}
        return None
