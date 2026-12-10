"""What the agents learned about a site, read from the knowledge package they export after every visit
(`<data>/projects/<project id>/website_knowledge/`, described in docs/ARCHITECTURE.md). The package is the agents' published
contract, so their database can change without this file changing. Every read is forgiving: a file or a field that isn't
there reads as empty, never as a crash."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ntests import paths
from ntests.models import Project


@dataclass
class Overview:
    purpose: str = ''
    journeys: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)  # validation and business rules observed or inferred, never guessed
    questions: list[str] = field(default_factory=list)
    visits: int = 0
    pages: int = 0
    flows_worked: int = 0
    flows_broken: int = 0
    flows_unclear: int = 0
    flows_untried: int = 0
    needs_login: int = 0
    controls_known: int = 0
    test_accounts: int = 0
    last_visit: str | None = None


@dataclass
class Page:
    page: str
    purpose: str
    confidence: float  # 0 to 1: how often what the agents read of the page held
    flows: int


@dataclass
class Flow:
    id: str
    page: str
    goal: str
    importance: int
    intent: str  # normal uses a feature properly, negative breaks one thing on purpose
    verdict: str
    status: str
    last_result: str
    times_done: int
    last_run: int
    steps: list[str]
    requires: list[str]
    produces: list[str]
    history: list[tuple[int, str]]  # its verdict on each visit that ran it, oldest first


@dataclass
class Journey:
    goal: str
    steps: list[str]
    verdict: str
    failed_at: str
    times_run: int
    last_run: int


@dataclass
class FieldRule:
    field: str
    rule: str
    value: str  # how sure: observed, inferred, unverified, contradicted or stale


@dataclass
class Observation:
    id: int
    run: int
    goal: str
    intent: str
    page: str
    went_to: str
    reply: list[str]
    tone: str
    calls: list[str]
    verdict: str
    explanation: str
    fields: list[str]  # names of the fields filled; the values stay with the agents


@dataclass
class VisitStats:
    run: int
    started: str
    ended: str
    actions: int
    new_relationships: int
    surprises: int
    llm_calls: int
    llm_seconds: float
    llm_tokens: int


@dataclass
class DataFlow:
    field: str
    from_page: str
    to_page: str
    seen: int


@dataclass
class DataCheck:
    flow: str
    kind: str
    passed: bool
    detail: str
    run: int


@dataclass
class Surprise:
    run: int
    component: str
    expected: str
    actual: str


@dataclass
class QualityIssue:
    rule: str
    severity: str
    example: str
    count: int


@dataclass
class PageQuality:
    """One kind of page as last checked: accessibility rules it fails, speed past Google's "poor" lines, and how much its look
    changed since the visit before (0 to 1). From the learner's `quality/pages.json`."""
    page: str
    run: int
    issues: list[QualityIssue]
    slow: list[str]
    looks_changed: float | None


@dataclass
class Change:
    """A flow whose result changed between two visits: it broke, or it was fixed."""
    flow_id: str
    goal: str
    page: str
    intent: str
    kind: str  # broke or fixed
    before_visit: int
    after_visit: int


# Reading JSON values that may be missing or of another type, as the package grows

def _compact(value: Any) -> str:
    return json.dumps(value, separators=(',', ':'), sort_keys=True)  # as serde_json writes a value: keys sorted


def text(v: Any, key: str) -> str:
    value = v.get(key) if isinstance(v, dict) else None
    if value is None:
        return ''
    return value if isinstance(value, str) else _compact(value)


def number(v: Any, key: str) -> int:
    value = v.get(key) if isinstance(v, dict) else None
    return int(value) if isinstance(value, (int, float)) else 0


def decimal(v: Any, key: str) -> float:
    value = v.get(key) if isinstance(v, dict) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def strings(v: Any, key: str) -> list[str]:
    """A list of strings, also when stored as JSON text inside the JSON."""
    value = v.get(key) if isinstance(v, dict) else None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
    if not isinstance(value, list):
        return []
    return [i if isinstance(i, str) else _compact(i) for i in value]


def quality_of(pages: Any) -> list[PageQuality]:
    def items(v, key):
        found = v.get(key) if isinstance(v, dict) else None
        return found if isinstance(found, list) else []

    looks = lambda p: p.get('looks_changed') if isinstance(p, dict) and isinstance(p.get('looks_changed'), (int, float)) \
        and not isinstance(p.get('looks_changed'), bool) else None
    return [PageQuality(page=text(p, 'page'), run=number(p, 'run'),
                        issues=[QualityIssue(text(i, 'rule'), text(i, 'severity'), text(i, 'example'), number(i, 'count'))
                                for i in items(p, 'issues')],
                        slow=[s for s in items(p, 'slow') if isinstance(s, str)], looks_changed=looks(p))
            for p in (pages if isinstance(pages, list) else [])]


def _by_visit(observed) -> dict[str, list[list]]:
    """(flow, visit, verdict) rows as each flow's verdict per visit, in the order seen; within a visit the last result counts."""
    by_flow: dict[str, list[list]] = {}
    for flow, visit, verdict in observed:
        visits = by_flow.setdefault(flow, [])
        if visits and visits[-1][0] == visit:
            visits[-1][1] = verdict
        else:
            visits.append([visit, verdict])
    return by_flow


def changes_from(observed: list[tuple[str, int, str]]) -> list[tuple[str, str, int, int]]:
    """Changes from per-visit verdicts, given as (flow, visit, verdict) in the order they were seen. A visit's verdict for a
    flow is the last one in it; unclear results say nothing either way, so they are skipped."""
    judged = [o for o in observed if o[2] in ('worked', 'did_not_work')]
    return [(flow, 'fixed' if after == 'worked' else 'broke', before_visit, after_visit)
            for flow, visits in _by_visit(judged).items() if len(visits) >= 2
            for (before_visit, before), (after_visit, after) in [visits[-2:]] if before != after]


class Site:
    def __init__(self, dir: Path):
        self.dir = dir

    @staticmethod
    def open(project: Project) -> Site | None:
        """What is known about a project's site, or None if the agents haven't exported anything for it yet."""
        dir = paths.knowledge_dir(project.id)
        return Site(dir) if (dir / 'manifest.json').is_file() else None

    def read(self, name: str) -> Any:
        """One file of the package as a JSON value; None when it isn't there or can't be read."""
        try:
            return json.loads((self.dir / name).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None

    def list(self, name: str) -> list:
        found = self.read(name)
        return found if isinstance(found, list) else []

    def goals(self) -> dict[str, str]:
        return {text(f, 'id'): text(f, 'goal') for f in self.list('behaviour/flows.json')}

    def _names(self) -> dict[str, str]:
        return {text(c, 'id'): text(c, 'name') for c in self.list('components/component_inventory.json')}

    def _verdicts(self) -> list[tuple[str, int, str]]:
        """The observation log as (flow, visit, verdict), oldest first."""
        return [(text(o, 'flow'), number(o, 'run'), text(o, 'verdict')) for o in self.list('evidence/observations.json')]

    def _claims(self, name: str) -> list[str]:
        return [text(c, 'claim') for c in self.list(name) if text(c, 'status') in ('observed', 'inferred')]

    def overview(self) -> Overview:
        profile = self.read('website_profile.json')
        flows = self.list('behaviour/flows.json')
        visits = self.list('history/visits.json')
        count = lambda verdict: sum(text(f, 'verdict') == verdict for f in flows)
        ended = [text(v, 'ended') for v in visits if text(v, 'ended')]
        return Overview(
            purpose=text(profile, 'purpose'), journeys=strings(profile, 'journeys'),
            rules=self._claims('application_data/validation_rules.json') + self._claims('business_knowledge/business_rules.json'),
            questions=strings(profile, 'questions'), visits=len(ended),
            pages=sum(bool(text(p, 'purpose')) for p in self.list('structure/pages.json')),
            flows_worked=count('worked'), flows_broken=count('did_not_work'), flows_unclear=count('unclear'),
            flows_untried=sum(number(f, 'times_done') == 0 and text(f, 'status') == 'todo' for f in flows),
            needs_login=sum(text(f, 'status') == 'needs_login' for f in flows),
            controls_known=len(self.list('components/component_inventory.json')), test_accounts=len(self.test_accounts()),
            last_visit=max(ended) if ended else None)

    def pages(self) -> list[Page]:
        flows: dict[str, int] = {}
        for f in self.list('behaviour/flows.json'):
            flows[text(f, 'page')] = flows.get(text(f, 'page'), 0) + 1
        pages = [Page(page=text(p, 'route'), purpose=text(p, 'purpose'), confidence=decimal(p, 'confidence'),
                      flows=flows.get(text(p, 'route'), 0)) for p in self.list('structure/pages.json')]
        return sorted(pages, key=lambda p: p.page)

    def flows(self) -> list[Flow]:
        history = {flow: [tuple(v) for v in visits] for flow, visits in _by_visit(self._verdicts()).items()}
        flows = []
        for f in self.list('behaviour/flows.json'):
            steps = f.get('steps') if isinstance(f, dict) else None
            flows.append(Flow(
                id=text(f, 'id'), page=text(f, 'page'), goal=text(f, 'goal'), importance=number(f, 'importance'),
                intent=text(f, 'intent') or 'normal', verdict=text(f, 'verdict'), status=text(f, 'status'),
                last_result=text(f, 'last_result'), times_done=number(f, 'times_done'), last_run=number(f, 'last_visit'),
                steps=[text(s, 'name') or text(s, 'component') for s in steps] if isinstance(steps, list) else [],
                requires=strings(f, 'requires'), produces=strings(f, 'produces'), history=history.get(text(f, 'id'), [])))
        flows.sort(key=lambda f: (f.page, f.goal))
        flows.sort(key=lambda f: f.importance, reverse=True)
        return flows

    def journeys(self) -> list[Journey]:
        goals = self.goals()
        name = lambda id: goals.get(id, 'a flow no longer known')
        return [Journey(goal=text(j, 'goal'), steps=[name(s) for s in strings(j, 'steps')], verdict=text(j, 'verdict'),
                        failed_at=name(text(j, 'failed_at')) if text(j, 'failed_at') else '', times_run=number(j, 'times_run'),
                        last_run=number(j, 'last_visit'))
                for j in self.list('behaviour/workflows.json')]

    def field_rules(self) -> list[FieldRule]:
        """What the site showed about its fields: required, a pattern, a length. From the validation rule claims."""
        names = self._names()
        rules = [FieldRule(field=names.get(text(c, 'subject')) or text(c, 'subject'), rule=text(c, 'claim'), value=text(c, 'status'))
                 for c in self.list('application_data/validation_rules.json')]
        return sorted(rules, key=lambda r: r.field)

    def test_accounts(self) -> list[tuple[str, int]]:
        """Accounts the agents made on the site: the email of each, and the visit it was made in. Passwords stay with them."""
        accounts: list[tuple[str, int]] = []
        for row in self.list('application_data/test_data.json'):
            vals = row.get('vals') if isinstance(row, dict) else None
            email = next((v for _, v in sorted(vals.items()) if isinstance(v, str) and '@' in v), None) if isinstance(vals, dict) else None
            if email and all(a != email for a, _ in accounts):
                accounts.append((email, number(row, 'run')))
        return sorted(accounts, key=lambda a: a[1])

    def observations(self, limit: int, offset: int) -> list[Observation]:
        names = self._names()
        newest_first = list(reversed(self.list('evidence/observations.json')))[offset:offset + limit]
        return [Observation(
            id=number(o, 'id'), run=number(o, 'run'), goal=text(o, 'goal'), intent=text(o, 'intent'), page=text(o, 'page'),
            went_to=text(o, 'went_to'), reply=strings(o, 'reply'), tone=text(o, 'tone'), calls=strings(o, 'calls'),
            verdict=text(o, 'verdict'), explanation=text(o, 'explanation'),
            fields=[names.get(k) or k for k in sorted(o['typed'])] if isinstance(o, dict) and isinstance(o.get('typed'), dict) else [])
            for o in newest_first]

    def data_flow(self) -> list[DataFlow]:
        names = self._names()
        return [DataFlow(field=names.get(text(d, 'field'), text(d, 'field')), from_page=text(d, 'from_page'),
                         to_page=text(d, 'to_page'), seen=number(d, 'seen'))
                for d in self.list('application_data/data_flow.json')]

    def data_checks(self) -> list[DataCheck]:
        goals = self.goals()
        return [DataCheck(flow=goals.get(text(c, 'flow'), text(c, 'flow')), kind=text(c, 'kind'), passed=number(c, 'passed') != 0,
                          detail=text(c, 'detail'), run=number(c, 'run'))
                for c in self.list('behaviour/data_checks.json')]

    def page_quality(self) -> list[PageQuality]:
        return quality_of(self.read('quality/pages.json'))

    def surprises(self) -> list[Surprise]:
        names = self._names()
        return [Surprise(run=number(s, 'run'), component=names.get(text(s, 'component'), text(s, 'component')),
                         expected=text(s, 'expected'), actual=text(s, 'actual'))
                for s in self.list('behaviour/surprises.json')]

    def visits(self) -> list[VisitStats]:
        return [VisitStats(run=number(v, 'run'), started=text(v, 'started'), ended=text(v, 'ended'), actions=number(v, 'actions'),
                           new_relationships=number(v, 'new_edges'), surprises=number(v, 'surprises'),
                           llm_calls=number(v, 'llm_calls'), llm_seconds=decimal(v, 'llm_seconds'), llm_tokens=number(v, 'llm_tokens'))
                for v in self.list('history/visits.json')]

    def changes(self) -> list[Change]:
        """Flows that broke or were fixed between the last two visits that judged them, read from the observation log."""
        flows = {f.id: f for f in self.flows()}
        return [Change(flow_id=flow_id, goal=flows[flow_id].goal, page=flows[flow_id].page, intent=flows[flow_id].intent, kind=kind,
                       before_visit=before, after_visit=after)
                for flow_id, kind, before, after in changes_from(self._verdicts()) if flow_id in flows]

    @staticmethod
    def agent_report(project: Project) -> str | None:
        """The learning agent's own write-up, `site_knowledge.md`, if it wrote one."""
        try:
            return (paths.project_dir(project.id) / 'site_knowledge.md').read_bytes().decode('utf-8')  # as written, line ends too
        except (OSError, UnicodeDecodeError):
            return None
