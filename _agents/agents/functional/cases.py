"""
Test cases for the functional testing agent, built from what the learning agent knows about a site (its knowledge package),
never from guesses. Each case names the flows to run, in order with what they depend on first, and an oracle: what must hold
for the case to pass, taken from the evidence behind a claim. A case resting on observed evidence can confirm a bug; one
resting only on what the LLM inferred, or on a single observation, can only ask for review.

    cases = build_cases(KnowledgePackage(site_dir / 'website_knowledge'), feature='booking')
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from browser_use.learning_agent.knowledge import CONTRADICTED, OBSERVED, KnowledgePackage
from browser_use.learning_agent.understanding.experiments import SESSION_FACTS
from browser_use.learning_agent.understanding.site_state import SIGNED_IN

WORKFLOW, FEATURE, VALIDATION, ACCESS, DATA, API, COMPONENT, BEHAVIOUR, PAGE = (
    'workflow', 'feature', 'validation', 'access', 'data', 'api', 'component', 'behaviour', 'page')
CONFIRMABLE, REVIEW = 'confirmable', 'review'
MAX_CALLERS_OF_A_FEATURE = 3  # controls or page loads calling one endpoint; more is the site's background, like analytics


class TestCase(BaseModel):
    __test__ = False  # not a pytest class, despite the name

    id: str = ''
    kind: str
    title: str
    flows: list[str]  # flow ids, in the order they run: what the case depends on comes first
    oracle: dict[str, Any]  # what must hold, checked by the runner: see ORACLES
    expected: str  # the oracle in words, for the bug report
    evidence: list[str] = Field(default_factory=list)  # claim ids, or flow and endpoint names
    weight: Literal['confirmable', 'review'] = CONFIRMABLE
    pages: list[str] = Field(default_factory=list)
    fresh_session: bool = False  # run in a browser with nothing signed in or stored, like a first visit
    url: str = ''  # for a page case, which runs no flow: the page to open


# The oracles the runner knows. Every one is a property of what the site did, so it holds on any site:
ORACLES = {
    'last_worked': 'every flow worked, as before',
    'refused': 'the last flow was refused: an error reply, no write accepted, no move to another page',
    'shows_values_of': 'the last flow\'s page shows a value the named flow sent',
    'endpoint': 'calls to this endpoint answer with a status seen before and keep the fields seen before',
    'list_changes': 'the page\'s list of items changed (a filter, the next page)',
    'content_changes': 'what the page shows changed (a tab)',
    'list_ordered': 'the list came back in order (a sort)',
    'reload_keeps': 'what the flow left in the browser survives a reload',
    'repeat_answers': 'doing it twice gives the same second answer as before',
    'page_ok': 'the page loads without an error status, a server error or a JavaScript error',
}


def _id(*parts: str) -> str:
    return hashlib.sha256('|'.join(parts).encode()).hexdigest()[:10]


def _flow_of(subject: str) -> str:
    return subject.split(':', 1)[1] if subject.startswith('flow:') else ''


class _Knowledge:
    """The parts of a package the cases are built from, read once."""

    def __init__(self, package: KnowledgePackage):
        self.package = package
        self.flows = {f['id']: f for f in package.read('behaviour/flows.json')}
        self.journeys = package.read('behaviour/workflows.json')
        self.claims = package.claims()
        self.outcome = {_flow_of(c['subject']): c for c in self.claims if c['type'] == 'flow_outcome'}
        self.purposes = {p['route']: p.get('purpose') or '' for p in package.pages()}

    def setup_for(self, flow_id: str) -> list[str]:
        """What a flow needs run before it: the steps before it in the shortest journey holding it."""
        holding = sorted((j['steps'] for j in self.journeys if flow_id in j['steps']), key=len)
        return holding[0][:holding[0].index(flow_id)] if holding else []

    def weight_of(self, flow_id: str) -> str:
        claim = self.outcome.get(flow_id)
        return CONFIRMABLE if claim and claim['status'] == OBSERVED else REVIEW

    def goal(self, flow_id: str) -> str:
        return (self.flows.get(flow_id) or {}).get('goal', flow_id)

    def page(self, flow_id: str) -> str:
        return (self.flows.get(flow_id) or {}).get('page', '')

    def last_control(self, flow_id: str) -> str:
        steps = (self.flows.get(flow_id) or {}).get('steps') or []
        return steps[-1].get('component', '') if steps else ''


def _workflows(k: _Knowledge) -> list[TestCase]:
    cases = []
    for journey in k.journeys:
        weight = CONFIRMABLE if journey['verdict'] == 'worked' else REVIEW
        path = ' -> '.join(k.goal(s)[:40] for s in journey['steps'])
        cases.append(TestCase(kind=WORKFLOW, title=f'Workflow: {path}', flows=journey['steps'], oracle={'last_worked': True},
                              expected=f'Every step works in order: {path}', evidence=[f"journey:{journey['id']}"], weight=weight,
                              pages=[k.page(s) for s in journey['steps']], fresh_session=True))
    return cases


def _features(k: _Knowledge) -> list[TestCase]:
    """Each normal flow that worked, run again after what it needs."""
    cases = []
    for flow in k.flows.values():
        if flow['intent'] == 'normal' and flow['verdict'] == 'worked':
            cases.append(TestCase(kind=FEATURE, title=f"Works: {flow['goal']}", flows=[*k.setup_for(flow['id']), flow['id']],
                                  oracle={'last_worked': True}, expected=f"{flow['goal']} works, as it did before",
                                  evidence=[k.outcome[flow['id']]['id']] if flow['id'] in k.outcome else [], weight=k.weight_of(flow['id']),
                                  pages=[flow['page']]))
    return cases


def _validation(k: _Knowledge) -> list[TestCase]:
    """Each check the site refused, run again: it must still refuse. One the site accepted is a likely bug already seen, so it
    is run again to confirm it."""
    accepted = {_flow_of(c['subject']) for c in k.claims if c['type'] == 'unexpected_outcome'}
    cases = []
    for flow in k.flows.values():
        if flow['intent'] != 'negative' or (flow['verdict'] != 'worked' and flow['id'] not in accepted):
            continue
        cases.append(TestCase(kind=VALIDATION, title=f"Refuses: {flow['goal']}", flows=[*k.setup_for(flow['id']), flow['id']],
                              oracle={'refused': True, 'refused_before': flow['id'] not in accepted},
                              expected=f"The site refuses it: {flow['goal']}", evidence=[f"flow:{flow['id']}"],
                              weight=CONFIRMABLE, pages=[flow['page']]))
    return cases


def _access(k: _Knowledge) -> list[TestCase]:
    """A flow that needs something a fresh browser lacks, like a session, run without it: it must be refused. A need the server
    keeps, like an account made earlier, is still there in a fresh browser, so it makes no such case."""
    # What a form leaves behind, from any flow that sent it: a 2nd sign-in run while already signed in produces nothing new
    by_form: dict[str, set[str]] = {}
    for claim in k.claims:
        if claim['type'] == 'state_need':
            form = k.last_control(_flow_of(claim['subject']))
            by_form.setdefault(form, set()).update(e.removeprefix('produces:') for e in claim['evidence'] if e.startswith('produces:'))
    cases = []
    for claim in k.claims:
        flow_id = _flow_of(claim['subject'])
        needs = claim['claim'].rsplit(' needs ', 1)[-1].split(', ')
        made_here = set(by_form.get(k.last_control(flow_id), set()))
        if any(fact.startswith(('cookie:', 'local:', 'session:')) for fact in made_here):
            made_here.add(SIGNED_IN)  # a flow leaving a session behind is a sign-in, so "signed in" is its own doing too
        browser_needs = [n for n in needs if n.startswith(SESSION_FACTS) and n not in made_here]
        if claim['type'] == 'state_need' and flow_id in k.flows and claim['status'] != CONTRADICTED and browser_needs:
            cases.append(TestCase(kind=ACCESS, title=f'Needs what it needs: {k.goal(flow_id)} without it', flows=[flow_id],
                                  oracle={'refused': True}, expected=f"Refused without what it needs ({', '.join(browser_needs)})",
                                  evidence=[claim['id']], weight=CONFIRMABLE if claim['status'] == OBSERVED else REVIEW,
                                  pages=[k.page(flow_id)], fresh_session=True))
    return cases


def _data(k: _Knowledge) -> list[TestCase]:
    """A page found to show what another flow sent, run after that flow: it must show it again. A link learned from values
    typed in both is a workflow already; only shown-back links, with no field map, are about what a page displays."""
    cases = []
    for claim in k.claims:
        if claim['type'] != 'data_dependency' or 'makes unusable' in claim['claim'] or any(e.startswith('field:') for e in claim['evidence']):
            continue
        edge = next((e for e in claim['evidence'] if e.startswith('edge:')), '')
        reader, maker = (part.removeprefix('flow:') for part in edge.removeprefix('edge:').split('|')[::2]) if edge else ('', '')
        if reader in k.flows and maker in k.flows and claim['status'] != CONTRADICTED:
            cases.append(TestCase(kind=DATA, title=f'Shows what was sent: {k.goal(reader)} after {k.goal(maker)}',
                                  flows=[*k.setup_for(maker), maker, reader], oracle={'shows_values_of': maker},
                                  expected=f'{k.goal(reader)} shows the values {k.goal(maker)} sent', evidence=[claim['id']],
                                  weight=CONFIRMABLE if claim['status'] == OBSERVED else REVIEW, pages=[k.page(reader)]))
    return cases


def _api(k: _Knowledge) -> list[TestCase]:
    """Each endpoint seen more than once, through a normal flow whose own runs called it and were answered with success: a
    refusal check may never reach it, and a flow merely ending on the same button may never send the request."""
    called: dict[str, list[str]] = {}
    for observation in k.package.read('evidence/observations.json'):
        flow = k.flows.get(observation['flow']) or {}
        if flow.get('intent') == 'normal' and flow.get('verdict') == 'worked':
            for call in observation['calls']:
                method_route, status = call.rsplit(' ', 1)
                if status.startswith('2') and observation['flow'] not in called.get(method_route, []):
                    called.setdefault(method_route, []).append(observation['flow'])
    cases = []
    for endpoint in k.package.read('application_data/api_catalog.json'):
        name = f"{endpoint['method']} {endpoint['route']}"
        through = next(iter(called.get(name, [])), None)
        # Called from many controls and page loads with nothing in its answers, like an analytics beacon: the site's background,
        # not a feature. A product list called from every catalogue page answers with data, so it stays
        background = len(endpoint['called_by']) > MAX_CALLERS_OF_A_FEATURE and not endpoint['response']
        if through is None or endpoint['seen'] < 2 or background:
            continue
        keys = sorted(endpoint['response']) if isinstance(endpoint['response'], dict) else []
        cases.append(TestCase(kind=API, title=f'API answers as before: {name}', flows=[*k.setup_for(through), through],
                              oracle={'endpoint': name, 'statuses': sorted(endpoint['statuses']), 'keys': keys},
                              expected=f"{name} answers {', '.join(sorted(endpoint['statuses']))}" + (f" with {', '.join(keys)}" if keys else ''),
                              evidence=[f'api:{name}'], weight=CONFIRMABLE, pages=[k.page(through)]))
    return cases


def _components(k: _Knowledge) -> list[TestCase]:
    """Flows on a page's components: a sort must leave the list in order, the next page or a filter must change it, a tab what
    the page shows. These hold on any site, so a flow the learning agent never ran can still confirm a bug."""
    widgets = k.package.read('components/widgets.json')
    kinds = {(w['page'], str(m).strip().lower()): w['kind'] for w in widgets for m in w['members']}
    cases = []
    for flow in k.flows.values():
        steps = flow['steps']
        if flow['intent'] != 'normal' or len(steps) != 1:
            continue
        name = str(steps[0].get('name') or '').strip().lower()
        kind = kinds.get((flow['page'], name))  # which tab or page is shown is checked when the case runs: it changes
        sorting = str(steps[0].get('component', '')).startswith('component:select:')
        if kind in ('pagination', 'tabs', 'filters') or sorting:
            oracle = {'list_ordered': True} if sorting else {'content_changes': True} if kind == 'tabs' else {'list_changes': True}
            title = 'Sorts' if sorting else 'Shows another tab' if kind == 'tabs' else 'Changes the list'
            cases.append(TestCase(kind=COMPONENT, title=f"{title}: {flow['goal']}", flows=[flow['id']], oracle=oracle,
                                  expected=ORACLES[next(iter(oracle))], evidence=[f"flow:{flow['id']}"], pages=[flow['page']]))
    return cases


def _behaviour(k: _Knowledge) -> list[TestCase]:
    cases = []
    for claim in k.package.read('behaviour/experiments.json'):
        flow_id = _flow_of(claim['subject'])
        if flow_id not in k.flows:
            continue
        if claim['claim'].startswith('Doing '):
            second = claim['claim'].rsplit('then "', 1)[-1].rstrip('"')
            cases.append(TestCase(kind=BEHAVIOUR, title=f'Twice in a row: {k.goal(flow_id)}', flows=[*k.setup_for(flow_id), flow_id, flow_id],
                                  oracle={'repeat_answers': second}, expected=f'The second time it answers "{second}", as before',
                                  evidence=[claim['id']], weight=CONFIRMABLE, pages=[k.page(flow_id)]))
        elif 'survives a reload' in claim['claim']:
            cases.append(TestCase(kind=BEHAVIOUR, title=f'Survives a reload: {k.goal(flow_id)}', flows=[*k.setup_for(flow_id), flow_id],
                                  oracle={'reload_keeps': True}, expected=claim['claim'], evidence=[claim['id']], weight=CONFIRMABLE,
                                  pages=[k.page(flow_id)]))
    return cases


def _pages(k: _Knowledge) -> list[TestCase]:
    """Every page the learning agent opened must still load cleanly: a property of any site, needing no knowledge of what the
    page does, so it finds what was broken from the first visit too, like a link to a page that is gone."""
    return [TestCase(kind=PAGE, title=f"Page loads: {route['route']}", flows=[], oracle={'page_ok': True}, expected=ORACLES['page_ok'],
                     evidence=[f"page:{route['route']}"], pages=[route['route']], url=route['url'])
            for route in k.package.read('structure/routes.json') if route['opened'] and not route['blocked'] and route['url']]


def _mentions(case: TestCase, k: _Knowledge, words: list[str]) -> bool:
    """A case is about the feature when its title, its last flow's goal or page, or its endpoint names it. What a page is for
    is left out: a sign-in page described as "to book a seat" doesn't make signing in a booking case."""
    last = case.flows[-1] if case.flows else ''
    text = ' '.join([case.title, k.goal(last), k.page(last), *case.pages, str(case.oracle.get('endpoint', ''))]).lower()
    return all(re.search(rf'\b{re.escape(_stem(w))}', text) for w in words)


def _stem(word: str) -> str:
    """booking, booked and books all start with book: the feature is found however the user names it."""
    for ending in ('ing', 'ed', 'es', 's'):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[:-len(ending)]
    return word


def build_cases(package: KnowledgePackage, feature: str | None = None) -> list[TestCase]:
    """Every case the knowledge gives, or only those about a feature ("booking", "sign in"), each with what it depends on."""
    k = _Knowledge(package)
    cases = [*_workflows(k), *_features(k), *_validation(k), *_access(k), *_data(k), *_api(k), *_components(k), *_behaviour(k), *_pages(k)]
    words = [w for w in re.findall(r'\w+', (feature or '').lower()) if len(w) > 2]
    if words:
        cases = [c for c in cases if _mentions(c, k, words)]
    seen, unique = set(), []
    for case in cases:
        case.id = _id(case.kind, *case.flows, case.url, str(sorted(case.oracle.items())))
        if case.id not in seen:
            seen.add(case.id)
            unique.append(case)
    order = [PAGE, WORKFLOW, FEATURE, ACCESS, VALIDATION, DATA, API, COMPONENT, BEHAVIOUR]
    return sorted(unique, key=lambda c: (c.weight != CONFIRMABLE, order.index(c.kind)))


def cases_to_markdown(cases: list[TestCase], package: KnowledgePackage) -> str:
    goals = {f['id']: f['goal'] for f in package.read('behaviour/flows.json')}
    lines = [f"# Test cases for {package.manifest['website']}", '', f'{len(cases)} cases from knowledge version {package.manifest["knowledge_version"]}.', '',
             '| Case | Kind | Can confirm a bug | Steps | Expected |', '| :--- | :--- | :--- | :--- | :--- |']
    for case in cases:
        steps = ' → '.join(goals.get(f, f)[:40] for f in case.flows)
        lines.append(f"| {case.title[:70]} | {case.kind} | {'yes' if case.weight == CONFIRMABLE else 'review only'} | {steps} | {case.expected[:90]} |")
    return '\n'.join(lines) + '\n'
