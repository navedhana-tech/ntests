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
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from qa_agents.learning_agent.form_checks import _wrong_value
from qa_agents.learning_agent.knowledge import CONTRADICTED, OBSERVED, KnowledgePackage
from qa_agents.learning_agent.learning_memory import flow_id_of
from qa_agents.learning_agent.understanding.experiments import SESSION_FACTS
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN

WORKFLOW, FEATURE, VALIDATION, ACCESS, DATA, API, COMPONENT, BEHAVIOUR, PAGE = (
    'workflow', 'feature', 'validation', 'access', 'data', 'api', 'component', 'behaviour', 'page')
CONFIRMABLE, REVIEW = 'confirmable', 'review'
Weight = Literal['confirmable', 'review']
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
    # Flows the learning agent never ran, designed from an operation (a field left empty, a value one past its limit). The runner
    # adds each to its copy of the memory before running it; a value of TYPED is replaced by what the flow before it typed
    plans: list[dict[str, Any]] = Field(default_factory=list)
    technique: str = ''  # for a designed case: positive, required, format, boundary, workflow


# The oracles the runner knows. Every one is a property of what the site did, so it holds on any site:
ORACLES = {
    'last_worked': 'every flow worked, as before',
    'never_worked': 'with last_worked: the flow did not work when learned, so failing again is for review, never a bug by itself',
    'refused': 'the last flow was refused: an error reply, no write accepted, no move to another page',
    'shows_values_of': 'the last flow\'s page shows a value the named flow sent',
    'endpoint': 'calls to this endpoint answer with a status seen before and keep the fields seen before',
    'list_changes': 'the page\'s list of items changed (a filter, the next page)',
    'content_changes': 'what the page shows changed (a tab)',
    'list_ordered': 'the list came back in order (a sort)',
    'reload_keeps': 'what the flow left in the browser survives a reload',
    'repeat_answers': 'doing it twice gives the same second answer as before',
    'page_ok': 'the page loads without an error status, a server error or a JavaScript error',
    'reads_back': 'the flow worked, and a page where its result shows holds the values it sent',
    'resend_without': "the form's own request, sent again with one field empty, is refused (4xx)",
    'resend_signed_out': "the form's own request, sent again with no session, is refused (4xx or a redirect)",
    'counts': 'a list of the records counts one more after the form added one',
    'answers': 'the form was sent and answered without a server error',
}
TYPED = '{typed}'  # in a plan's step: the longest value the flow before it typed, known only once that flow has run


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
        self.urls = {r['route']: r['url'] for r in package.read('structure/routes.json') if r.get('url')}
        self.data_flow = package.read('application_data/data_flow.json') if 'application_data/data_flow.json' in package.manifest.get('files', []) else []
        # A package exported before operations were modelled has none: its cases are the replayed ones only
        self.operations = package.read('behaviour/operations.json') if 'behaviour/operations.json' in package.manifest.get('files', []) else []
        # A form that worked once and then met what it made before (409 for the same email) still works: its last verdict says less
        self.worked = {o['flow'] for o in package.read('evidence/observations.json') if o['verdict'] == 'worked'}
        # Flows whose answer, when they worked, repeated what was typed, like "Booked for 2026-12-15": it must still
        self.echoes = {o['flow'] for o in package.read('evidence/observations.json') if o['verdict'] == 'worked' and echoed(o)}

    def setup_for(self, flow_id: str) -> list[str]:
        """What a flow needs run before it: the steps before it in the shortest journey holding it. Or, where its page's
        address carries what another page's form was given (a confirm page at ?email=the address just signed up with), that
        form, run again: the old address leads to an account already confirmed, a one-time link already used."""
        holding = sorted((j['steps'] for j in self.journeys if flow_id in j['steps']), key=len)
        if holding:
            return holding[0][:holding[0].index(flow_id)]
        page = self.page(flow_id)
        # The flow's own address, as it was learned at: the page's first one may have been opened bare
        if not ((self.flows.get(flow_id) or {}).get('query') or urlsplit(self.urls.get(page, '')).query):
            return []
        for row in self.data_flow:
            if row['to_page'] == page and row['from_page'] != page:
                maker = next((f['id'] for f in self.flows.values() if f['page'] == row['from_page'] and f['intent'] == 'normal'
                              and f['id'] in self.worked and row['field'] in {s.get('component') for s in f.get('steps') or []}), None)
                if maker is not None:
                    return [maker]
        return []

    def weight_of(self, flow_id: str) -> Weight:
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


ECHO_LENGTH = 4  # shorter values turn up in an answer by chance


def echoed(observation: dict) -> list[str]:
    """The values typed that the site's answer repeated, beyond the server's status line: "Shipping to Paris" for Paris."""
    said = ' '.join(line for line in observation.get('reply') or [] if not line.startswith('The server answered')).lower()
    return [str(v) for v in (observation.get('typed') or {}).values() if len(str(v)) >= ECHO_LENGTH and str(v) != '***' and str(v).lower() in said]


def _features(k: _Knowledge) -> list[TestCase]:
    """Each normal flow that worked, run again after what it needs."""
    cases = []
    sends = {f for op in k.operations for f in op['flows']['normal']}  # a form that never worked has its "Answers:" case instead
    for flow in k.flows.values():
        if flow['intent'] == 'normal' and flow['verdict'] == 'worked':
            cases.append(TestCase(kind=FEATURE, title=f"Works: {flow['goal']}", flows=[*k.setup_for(flow['id']), flow['id']],
                                  oracle={'last_worked': True, **({'echoes': True} if flow['id'] in k.echoes else {}),
                                          # Moving items by hand, then saving, must survive a reload, as a person comes back to it
                                          **({'order_kept': True} if any(s.get('action') == 'drag' for s in flow['steps']) else {})},
                                  expected=f"{flow['goal']} works, as it did before" + (', and its answer repeats what was entered' if flow['id'] in k.echoes else ''),
                                  evidence=[k.outcome[flow['id']]['id']] if flow['id'] in k.outcome else [],
                                  # An answer seen repeating what was entered is itself observed, so leaving it out is no guess
                                  weight=CONFIRMABLE if flow['id'] in k.echoes else k.weight_of(flow['id']),
                                  pages=[flow['page']]))
        elif flow['intent'] == 'normal' and flow['verdict'] == 'did_not_work' and flow['steps'] and flow['id'] not in sends:
            # Seen not working while learning, like a sort that left the order as it was: tried again, and still failing is for a
            # person to look at, never a bug by itself, as the agent may have used it wrongly
            cases.append(TestCase(kind=FEATURE, title=f"Works: {flow['goal']}", flows=[*k.setup_for(flow['id']), flow['id']],
                                  oracle={'last_worked': True, 'never_worked': True},
                                  expected=f"{flow['goal']} works; it did not when it was learned ({str(flow.get('last_result') or '')[:80]})",
                                  evidence=[k.outcome[flow['id']]['id']] if flow['id'] in k.outcome else [], weight=REVIEW, pages=[flow['page']]))
    return cases


def _validation(k: _Knowledge) -> list[TestCase]:
    """Each check the site refused, run again: it must still refuse. One the site accepted is a likely bug already seen, so it
    is run again to confirm it."""
    accepted = {_flow_of(c['subject']) for c in k.claims if c['type'] == 'unexpected_outcome'}
    cases = []
    for flow in k.flows.values():
        if flow['intent'] != 'negative' or (flow['verdict'] != 'worked' and flow['id'] not in accepted):
            continue
        if str((flow['steps'] or [{}])[-1].get('component') or '').startswith('component:a:'):
            continue  # following a link sends nothing to refuse: "Attempt to log in" that only opened the sign-in page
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


PAGING = re.compile(r'(^|[._])(page|pages|next|cursor|offset|limit|has_more|per_page|page_size|total_pages)$', re.IGNORECASE)
TOTAL = re.compile(r'^(total|count|total_count|totalcount|total_items|total_results)$', re.IGNORECASE)
OWNER = re.compile(r'(^|[._\]])(user|owner|account|customer|member|author|(created|updated|modified)_by)(_?id)?$', re.IGNORECASE)


def _signed_out(k: _Knowledge, drafted: list[TestCase]) -> list[TestCase]:
    """A write a site with sign-in has only seen done signed in, or whose records name their owner (user_id), sent again
    with no session, as by a visitor who never signed in: it must be refused. The form is filled signed in, so a page that
    hides it from visitors still yields the request, and only the server's own answer is judged. An owner's field is the site's own word that such a
    record belongs to someone; seen only signed in is a guess, so that alone asks for review. A form with a password field
    makes accounts, which visitors do, so it gets none."""
    # ponytail: a site that lets guests check out and still names an owner field would be called wrong here; a requirement can say so
    if not any(op['kind'] == 'sign-in' for op in k.operations):
        return []
    answers = {f"{e['method']} {e['route']}": e['response'] for e in k.package.read('application_data/api_catalog.json')}
    runs_of: dict[str, list[dict[str, Any]]] = {}
    for observation in k.package.read('evidence/observations.json'):
        runs_of.setdefault(observation['flow'], []).append(observation)
    tried = {c.flows[-1] for c in drafted if c.kind == ACCESS}
    cases = []
    for op in k.operations:
        flow = _best_normal(k, op)
        request = op['submit']['request']
        if op['kind'] not in WRITES or not request or not flow or flow in tried or any(f['type'] == 'password' for f in op['fields']):
            continue
        worked = [o for f in op['flows']['normal'] for o in runs_of.get(f, []) if o['verdict'] == 'worked']
        only_signed_in = bool(worked) and all(any(fact.startswith(SESSION_FACTS) for fact in o['facts_before']) for o in worked)
        owner = next((p for p in key_paths(answers.get(request)) if OWNER.search(p)), '')
        if owner or only_signed_in:
            why = f'its records name their owner ({owner})' if owner else 'it was only ever done signed in'
            cases.append(TestCase(kind=ACCESS, title=f"Signed out: {op['name']} without signing in", flows=[*k.setup_for(flow), flow],
                                  oracle={'resend_signed_out': {'request': request}},
                                  expected=f'{request} sent with no session, as by a visitor who never signed in, is refused: {why}',
                                  evidence=[f"operation:{op['id']}", f'api:{request}'], weight=CONFIRMABLE if owner else REVIEW, pages=[op['page']]))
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


def key_paths(value: Any, prefix: str = '') -> list[str]:
    """Every field of a JSON answer, nested ones by their path (user.id, bookings[].note), so an object missing from inside
    the answer shows. A list that came empty is marked by its path and [], as nothing inside it can be read."""
    paths: list[str] = []
    for key, inner in (value.items() if isinstance(value, dict) else []):
        path = f'{prefix}{key}'
        paths.append(path)
        if isinstance(inner, dict):
            paths += key_paths(inner, path + '.')
        elif isinstance(inner, list):
            paths += [path + '[]'] if not inner else [p for item in inner for p in key_paths(item, path + '[].')]
    return sorted(set(paths))


def missing_paths(expected: list[str], answered: list[str]) -> list[str]:
    """What the answer lacks of what was seen before: nothing inside a list that came empty, and no "was empty" marker."""
    empty = [p for p in answered if p.endswith('[]')]
    return [p for p in expected if p not in answered and not p.endswith('[]') and not any(p.startswith(e + '.') for e in empty)]


def _api(k: _Knowledge, stated: dict[str, Any] | None = None) -> list[TestCase]:
    """Each endpoint seen more than once, through a normal flow whose own runs called it and were answered with success: a
    refusal check may never reach it, and a flow merely ending on the same button may never send the request. stated: what
    a person says an answer must hold, by endpoint ({"POST /api/login": {"has": ["user.id"]}}), checked with what was seen, so a
    field the site never sent, even from the first visit, fails."""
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
        must = [str(p) for p in ((stated or {}).get(name) or {}).get('has', [])]
        keys = sorted(set(key_paths(endpoint['response'])) | set(must))
        cases.append(TestCase(kind=API, title=f'API answers as before: {name}', flows=[*k.setup_for(through), through],
                              oracle={'endpoint': name, 'statuses': sorted(endpoint['statuses']), 'keys': keys},
                              expected=f"{name} answers {', '.join(sorted(endpoint['statuses']))}" + (f" with {', '.join(keys)}" if keys else '')
                              + (f" ({', '.join(must)} by the requirements)" if must else ''),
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


PLAIN_TEXT = ('', 'text', 'textarea', 'search', 'input')
WRITES = ('create', 'update')
REQUIREMENT_KEYS = ('required', 'maxlength', 'minlength', 'min', 'max', 'pattern')


def apply_requirements(operations: list[dict[str, Any]], requirements: dict[str, Any]) -> None:
    """What a person says the site must do, as constraints on an operation's fields: the oracle for what no tool can call a bug
    from the site alone, like a limit it never declares. Shape, by operation name and field name (any case, part of the name):

        {"Add Employee": {"First Name": {"required": true, "maxlength": 30}, "Age": {"min": 18, "max": 99}}}

    Under "api", what an endpoint's answer must hold, checked by its API case: {"api": {"POST /api/login": {"has": ["user.id"]}}}
    """
    for op in operations:
        for op_name, fields in requirements.items():
            if op_name == 'api' or op_name.lower() not in f"{op['name']} {op['id']}".lower():
                continue
            for field in op['fields']:
                for field_name, wanted in fields.items():
                    if field_name.lower() in field['name'].lower():
                        wanted = {k: v for k, v in wanted.items() if k in REQUIREMENT_KEYS}
                        field.update({k: v if k == 'required' else str(v) for k, v in wanted.items()})
                        field['from'] = {**field['from'], 'requirement': sorted(wanted)}


def _source(field: dict[str, Any], constraint: str) -> str:
    """Where a constraint came from, for the expected result: a requirement beats the field's HTML beats what the site said."""
    origin = field.get('from') or {}
    if constraint in origin.get('requirement', []):
        return 'the requirements'
    if constraint in origin.get('html', []) or constraint == 'type':
        return "the field's HTML"
    if constraint in origin.get('refused', []):
        return 'the server refusing the form without it before'
    if constraint in origin.get('sign_in', []):
        return 'the sign-in form, which asks for it'
    return 'what the site said before'


def _designed(k: _Knowledge, covered: set[str]) -> list[TestCase]:
    """Cases designed from each operation by technique, each expected result taken from a declared constraint, the server's
    answer or a requirement, never from "as last time". So a bug present from the first visit, like a required field the site
    doesn't enforce, fails. covered: flows another case already checks the same way."""
    cases = []
    for op in k.operations:
        button = {'component': op['submit']['control'], 'name': op['name']}
        fields = op['fields']
        step = lambda f, value='': {'component': f['component'], 'name': f['name'], 'value': value}

        def plan(goal: str, steps: list[dict[str, Any]], outcome: str) -> dict[str, Any]:
            steps = [*steps, button]  # noqa: B023 - called within this iteration
            return {'id': flow_id_of(op['url'], steps), 'url': op['url'], 'goal': goal, 'steps': steps, 'intent': 'negative',  # noqa: B023 - called within this iteration
                    'outcome': outcome, 'expect': 'shows_message'}

        def check(technique: str, goal: str, steps: list[dict[str, Any]], expected: str, field: dict[str, Any], refused: bool = True,
                  weight: Weight = CONFIRMABLE) -> None:
            designed = plan(goal, steps, 'error' if refused else 'success')
            if designed['id'] in covered:
                return
            cases.append(TestCase(kind=VALIDATION, technique=technique, title=f"{technique.title()}: {goal}", flows=[designed['id']],  # noqa: B023 - called within this iteration
                                  oracle={'refused': True} if refused else {'last_worked': True}, expected=expected,
                                  evidence=[f"operation:{op['id']}", f"field:{field['component']}"], weight=weight, pages=[op['page']], plans=[designed]))  # noqa: B023 - called within this iteration

        others = lambda field: [step(f) for f in fields if f is not field]  # noqa: B023 - called within this iteration
        sent = _best_normal(k, op)
        for field in fields:
            name = field['name']
            if field['required']:
                check('required', f'Leave {name} empty and use {op["name"]}', others(field),
                      f'Refused: {name} is required, by {_source(field, "required")}', field)
            if field['required'] and op['submit']['request'] and sent in k.worked:
                # The same request the form sends, sent again with this field empty: the browser's own checks, like a required
                # attribute, can stop the form, but never a request, so only this shows whether the server checks it too
                request = op['submit']['request']
                cases.append(TestCase(kind=VALIDATION, technique='server', title=f"Required on the server: {op['name']} sent with {name} empty",
                                      flows=[*k.setup_for(sent), sent], oracle={'resend_without': {'request': request, 'field': field['component']}},
                                      expected=f'The server refuses {request} with {name} empty (4xx), by {_source(field, "required")}',
                                      evidence=[f"operation:{op['id']}", f"field:{field['component']}", f'api:{request}'], pages=[op['page']]))
            attrs = {'type': field['type'], 'pattern': field.get('pattern'), 'minlength': field.get('minlength')}
            wrong = _wrong_value({'attributes': {k: v for k, v in attrs.items() if v}}, [tuple(r) for r in field['rules']])
            if wrong and field['type'] != 'password':
                check('format', f'Enter {wrong!r} in {name} and use {op["name"]}', [*others(field), step(field, wrong)],
                      f"Refused: {wrong!r} is not what {name} takes, by {_source(field, 'pattern' if field.get('pattern') else 'type')}", field)
            text = field['type'] in PLAIN_TEXT
            limits = dict(field['rules'])
            shortest = str(field.get('minlength') or limits.get('min_length') or '')
            longest = str(field.get('maxlength') or limits.get('max_length') or '')
            if text and shortest.isdigit() and int(shortest) > 1:
                n = int(shortest)
                check('boundary', f'Enter {n - 1} characters in {name} (fewest {n}) and use {op["name"]}', [*others(field), step(field, 'a' * (n - 1))],
                      f'Refused: {name} takes at least {n} characters, by {_source(field, "minlength")}', field)
            if text and longest.isdigit():
                n = int(longest)
                if field.get('maxlength') is None:  # HTML's maxlength stops typing at n, so one more is testable only where the site says it
                    check('boundary', f'Enter {n + 1} characters in {name} (most {n}) and use {op["name"]}', [*others(field), step(field, 'a' * (n + 1))],
                          f'Refused: {name} takes at most {n} characters, by {_source(field, "max_length")}', field)
                # Exactly the limit must be taken. Other fields get values the site took before, which a form that makes records may
                # refuse as already taken, so there it asks for review
                check('boundary', f'Enter {n} characters in {name} (most {n}) and use {op["name"]}', [*others(field), step(field, 'a' * n)],
                      f'Accepted: {name} takes {n} characters, by {_source(field, "maxlength")}', field, refused=False,
                      weight=REVIEW if op['kind'] == 'create' else CONFIRMABLE)
            for edge, bad in (('min', -1), ('max', 1)):
                if field['type'] == 'number' and re.fullmatch(r'-?\d+', str(field.get(edge) or '')):
                    value = str(int(field[edge]) + bad)
                    check('boundary', f'Enter {value} in {name} ({edge} {field[edge]}) and use {op["name"]}', [*others(field), step(field, value)],
                          f'Refused: {name} must be {"at least" if edge == "min" else "at most"} {field[edge]}, by {_source(field, edge)}', field)
        cases += _positive(k, op) + _counted(k, op) + _answers(k, op)
    return cases


def listing(answer: Any) -> tuple[str, str] | None:
    """(the key of the one list of records in a GET answer, '' for a bare list; a count stated next to it, or ''). None for an
    answer that lists no records, or pages them with no count stated: what it shows of a list then says nothing of its size."""
    if isinstance(answer, list):
        return ('', '') if answer and isinstance(answer[0], dict) else None
    if not isinstance(answer, dict):
        return None
    lists = [key for key, value in answer.items() if isinstance(value, list) and value and isinstance(value[0], dict)]
    total = next((key for key, value in answer.items() if TOTAL.match(key) and value == 'number'), '')
    if len(lists) != 1 or (any(PAGING.search(key) for key in answer) and not total):
        return None
    return lists[0], total


def _counted(k: _Knowledge, op: dict[str, Any]) -> list[TestCase]:
    """What adds a record adds one to where such records are listed: the count stated next to the list, or the records the
    list holds when it isn't paged, read before and after. Nothing is checked where neither can be read."""
    flow = _best_normal(k, op)
    if op['kind'] != 'create' or not flow or flow not in k.worked:
        return []
    answers = {f"{e['method']} {e['route']}": e['response'] for e in k.package.read('application_data/api_catalog.json')}
    cases = []
    for endpoint in dict.fromkeys(place['endpoint'] for place in op['shows_in'] if place['endpoint'] and '{' not in place['endpoint']):
        found = listing(answers.get(endpoint))
        if found is None:
            continue
        items, total = found
        what = f'the {total} it states' if total else 'the records it lists'
        cases.append(TestCase(kind=FEATURE, technique='positive', title=f"Counted: {op['name']} adds one to {what} at {endpoint}",
                              flows=[*k.setup_for(flow), flow], oracle={'counts': {'endpoint': endpoint, 'items': items, 'total': total}},
                              expected=f"{endpoint} counts one more after {op['name']}: {what}", evidence=[f"operation:{op['id']}", f'api:{endpoint}'],
                              pages=[op['page']]))
    return cases


def _answers(k: _Knowledge, op: dict[str, Any]) -> list[TestCase]:
    """A form none of whose normal runs worked still has a case: sent with values that fit, as its best run typed them, the
    server must answer it without a server error. "Worked" may rest on what can't be had (an account to reset), but no form
    may break the server, so this holds on any site, from the first visit. A form whose run worked has its "Works:" case."""
    flow = _best_normal(k, op)
    if not flow or flow in k.worked:
        return []
    return [TestCase(kind=FEATURE, technique='positive', title=f"Answers: {op['name']} with values that fit", flows=[*k.setup_for(flow), flow],
                     oracle={'answers': True}, expected=f"The server answers {op['submit']['request'] or op['name']} without a server error (5xx)",
                     evidence=[f"operation:{op['id']}"], pages=[op['page']])]


def _best_normal(k: _Knowledge, op: dict[str, Any]) -> str:
    normal = [k.flows[f] for f in op['flows']['normal'] if f in k.flows]
    best = max(normal, key=lambda f: (f['id'] in k.worked, f['verdict'] == 'worked', f['times_done']), default=None)
    return best['id'] if best else ''


def _positive(k: _Knowledge, op: dict[str, Any]) -> list[TestCase]:
    """What makes or changes a record must make it readable where such records show: the server's word plus the read-back,
    not the page's tone. Then, where a search shows those records, finding it by what was typed (create, then find)."""
    flow = _best_normal(k, op)
    if op['kind'] not in WRITES or not flow:
        return []
    cases = []
    # Where records are listed, not where a value merely turned up: a sign-in page shows the email typed into it, and the page
    # the form went to may only echo it ("Account created for ..."). Neither is a place the record is kept
    echoes = {o['page'] for o in k.operations if o['kind'] == 'sign-in'} | {op['success']['went_to']}
    # A page that showed them only in reply to one of its controls ("Show my bookings") shows nothing on load: a data case runs
    # that control after the form instead
    observations = k.package.read('evidence/observations.json')
    sent = {str(v) for o in observations if o['flow'] in op['flows']['normal'] for v in o['typed'].values() if len(str(v)) >= 6}
    on_demand = {k.flows[o['flow']]['page'] for o in observations if o['flow'] in k.flows and any(v in ' '.join(o['reply']) for v in sent)}
    seen_shown = [p for place in op['shows_in'] if not place['endpoint'] for p in place['pages'] if p not in echoes | on_demand]  # seen holding typed values before
    answers = {f"{e['method']} {e['route']}": e['response'] for e in k.package.read('application_data/api_catalog.json')}
    # A page that loads these records from an answer that pages them may not list a new one; an answer with no paging gives them all
    whole = [p for place in op['shows_in'] if place['endpoint'] and not any(PAGING.search(q) for q in key_paths(answers.get(place['endpoint'])))
             for p in place['pages']]
    by_api = [p for place in op['shows_in'] if place['endpoint'] for p in place['pages']]
    pages = [p for p in dict.fromkeys(seen_shown + whole + by_api) if p in k.urls and p != op['page']]
    if pages:
        # Only a page seen showing typed values before, or one that loads all such records, can confirm a bug
        # ponytail: a page that shows only part of a whole answer (the newest 10) would be called wrong; seen_shown covers most sites
        sure = {*seen_shown, *whole}
        cases.append(TestCase(kind=FEATURE, technique='positive', title=f"Saved and shown: {op['name']} reads back on {pages[0]}",
                              flows=[*k.setup_for(flow), flow], oracle={'reads_back': [k.urls[p] for p in pages[:2]]},
                              expected=f"{op['name']} is accepted and what it sent shows on {pages[0]}", evidence=[f"operation:{op['id']}"],
                              weight=CONFIRMABLE if pages[0] in sure else REVIEW, pages=[op['page'], *pages[:2]]))
    for search in k.operations:
        if search['kind'] != 'search' or search['page'] not in pages or not search['fields']:
            continue
        box = search['fields'][0]
        steps = [{'component': box['component'], 'name': box['name'], 'value': TYPED},
                 {'component': search['submit']['control'], 'name': search['name']}]
        find = {'id': flow_id_of(search['url'], steps), 'url': search['url'], 'goal': f"Find what {op['name']} made with {search['name']}",
                'steps': steps, 'intent': 'negative', 'outcome': 'success', 'expect': 'changes_content'}
        cases.append(TestCase(kind=WORKFLOW, technique='workflow', title=f"Workflow: {op['name']}, then find it with {search['name']}",
                              flows=[*k.setup_for(flow), flow, find['id']], oracle={'shows_values_of': flow},
                              expected=f"What {op['name']} made is found by {search['name']}", evidence=[f"operation:{op['id']}", f"operation:{search['id']}"],
                              weight=REVIEW, pages=[op['page'], search['page']], plans=[find]))
    return cases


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


def build_cases(package: KnowledgePackage, feature: str | None = None, requirements: dict[str, Any] | None = None) -> list[TestCase]:
    """Every case the knowledge gives, or only those about a feature ("booking", "sign in"), each with what it depends on.
    requirements: what a person says the site must do (see apply_requirements), checked as well as what the site declares."""
    k = _Knowledge(package)
    apply_requirements(k.operations, requirements or {})
    validation = _validation(k)
    covered = {c.flows[-1] for c in validation}
    access = _access(k)
    cases = [*_workflows(k), *_features(k), *validation, *_designed(k, covered), *access, *_signed_out(k, access), *_data(k),
             *_api(k, (requirements or {}).get('api')), *_components(k), *_behaviour(k), *_pages(k)]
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


