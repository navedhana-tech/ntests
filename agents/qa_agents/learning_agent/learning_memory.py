"""
The site graph (SiteMemory) plus what this agent adds to it: what pages mean, learned flows, saved
locators, and how much the LLM was used in each run.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from qa_agents.knowledge.memory_graph import HAS_TEXT, LINKS_TO, PAGE, TEXT, SiteMemory, component_id, confidence, page_type_of
from qa_agents.learning_agent.control_locators import locators_of
from qa_agents.learning_agent.understanding.api_catalog import ApiCatalog
from qa_agents.learning_agent.understanding.corrections import Corrections
from qa_agents.learning_agent.understanding.data_checks import DataChecks
from qa_agents.learning_agent.understanding.dependencies import Dependencies
from qa_agents.learning_agent.understanding.entities import Entities
from qa_agents.learning_agent.understanding.experiments import Experiments
from qa_agents.learning_agent.understanding.field_rules import FieldRules
from qa_agents.learning_agent.understanding.journeys import Journeys
from qa_agents.learning_agent.understanding.observations import Observations
from qa_agents.learning_agent.understanding.page_quality import PageQuality
from qa_agents.learning_agent.understanding.page_templates import PageTemplates
from qa_agents.learning_agent.understanding.site_state import SiteState
from qa_agents.learning_agent.understanding.test_data import TestData
from qa_agents.learning_agent.understanding.widgets import Widgets

TODO, DONE, BLOCKED, DROPPED, NEEDS_LOGIN = 'todo', 'done', 'blocked', 'dropped', 'needs_login'
MAX_FAILURES = 3
MAX_NEEDS = 3  # flows a flow may depend on, the most recent first
CONFIRMED_NEEDS = 2  # observations before a need counts as learned rather than guessed

LEARNING_SCHEMA = """
CREATE TABLE IF NOT EXISTS page_meanings (website TEXT, page TEXT, purpose TEXT, run INTEGER, support INTEGER DEFAULT 0, doubts INTEGER DEFAULT 0, PRIMARY KEY (website, page));
CREATE TABLE IF NOT EXISTS controls_understood (website TEXT, component TEXT, avoid INTEGER DEFAULT 0, PRIMARY KEY (website, component));
CREATE TABLE IF NOT EXISTS learned_flows (
    website TEXT, id TEXT, page TEXT, url TEXT, goal TEXT, importance INTEGER, steps TEXT, source TEXT, status TEXT DEFAULT 'todo',
    failures INTEGER DEFAULT 0, times_done INTEGER DEFAULT 0, last_run INTEGER DEFAULT 0, last_result TEXT DEFAULT '',
    expect TEXT DEFAULT '', verdict TEXT DEFAULT '', intent TEXT DEFAULT 'normal', outcome TEXT DEFAULT '', PRIMARY KEY (website, id)
);
CREATE TABLE IF NOT EXISTS control_locators (
    website TEXT, component TEXT, locator TEXT, works INTEGER DEFAULT 0, fails INTEGER DEFAULT 0, PRIMARY KEY (website, component, locator)
);
CREATE TABLE IF NOT EXISTS llm_usage (website TEXT, run INTEGER, purpose TEXT, seconds REAL, succeeded INTEGER, prompt_tokens INTEGER DEFAULT 0, answer_tokens INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS llm_prompts (website TEXT, run INTEGER, purpose TEXT, prompt TEXT, answer TEXT);
CREATE TABLE IF NOT EXISTS discipline_log (
    website TEXT, run INTEGER, page TEXT, flow TEXT, intent TEXT, control TEXT, submit_type INTEGER, fields INTEGER, empty_fields TEXT,
    page_ready INTEGER, control_ready INTEGER, before_normal_flow INTEGER, unreadable INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS flow_needs (website TEXT, flow TEXT, needs TEXT DEFAULT '[]', failed_after TEXT, support INTEGER DEFAULT 1, PRIMARY KEY (website, flow));
CREATE TABLE IF NOT EXISTS site_overview (website TEXT PRIMARY KEY, run INTEGER, purpose TEXT, journeys TEXT, questions TEXT, evidence TEXT, rules TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS run_activity (website TEXT, run INTEGER, activity TEXT, times INTEGER DEFAULT 0, PRIMARY KEY (website, run, activity));
"""


@dataclass
class LearnedFlow:
    """A sequence of controls to use on one page. Each step is {'component', 'name', 'value'}."""
    id: str
    page: str
    url: str
    goal: str
    importance: int
    steps: list[dict[str, Any]]
    source: str
    status: str = TODO
    failures: int = 0
    times_done: int = 0
    last_run: int = 0
    last_result: str = ''
    expect: str = ''  # what should happen if the site works, as the LLM predicted
    verdict: str = ''  # what the evidence says: worked, did_not_work or unclear
    intent: str = 'normal'  # normal uses a feature properly, negative breaks one thing on purpose
    outcome: str = ''  # what the site's reply should mean: success or error


def flow_id_of(url: str, steps: list[dict[str, Any]]) -> str:
    """A flow's id is what it does: its controls and values, on its page. So another agent can name a flow before it exists."""
    identity = [(s['component'], s.get('action') or '', s.get('value') or '') for s in steps]
    scope = '' if len(steps) == 1 and steps[0]['component'] and not steps[0].get('value') else page_type_of(url)
    return hashlib.sha256(repr((scope, identity)).encode()).hexdigest()[:16]


def sign_in_flow(memory: Any, page: str) -> Any:
    """How the learning agent signed in on this page: a flow there that ran and either types a password or sends the form the
    learning agent saw sign in (it types the password a flow leaves out itself)."""
    def is_password(step: dict[str, Any]) -> bool:
        return ((memory.node(str(step.get('component') or '')) or {}).get('props') or {}).get('type') == 'password'
    def signs_in(flow: Any) -> bool:
        return any(map(is_password, flow.steps)) or (bool(flow.steps) and memory.test_data.signs_in(str(flow.steps[-1].get('component') or '')))
    # Its last verdict doesn't rule it out: one replay that ended on a page asking for the password again, say, is no reason to stop
    # signing in. Where the browser lands afterwards is the check. One that worked comes first, then one that ran
    ran = [f for f in memory.flows() if f.page == page and f.intent == 'normal' and f.status != BLOCKED and f.times_done and signs_in(f)]
    return min(ran, key=lambda f: (f.verdict != 'worked', f.verdict == 'did_not_work'), default=None)


COVERAGE_GAP = 'coverage_gap:'


class LearningMemory(SiteMemory):
    def __init__(self, storage_dir: Any, website: str, read_only: bool = False):
        super().__init__(storage_dir, website, read_only)
        self.db.executescript(LEARNING_SCHEMA)
        self.state = SiteState(self)  # what each flow needs and changes
        self.experiments = Experiments(self)  # flows run on purpose to test a guess
        self.field_rules = FieldRules(self)  # what each field must hold
        self.test_data = TestData(self)  # what the agent made on the site, accounts among it
        self.data_checks = DataChecks(self)  # what pages showed, checked against what was done
        self.templates = PageTemplates(self)  # pages built from one template
        self.entities = Entities(self)  # what the site deals in
        self.dependencies = Dependencies(self)  # flows that use data other flows made, with no link between them
        self.journeys = Journeys(self)  # chains of flows that reach a goal
        self.observations = Observations(self)  # every flow run as seen, and what is read from all of them
        self.api = ApiCatalog(self)  # the site's own API: endpoints, their shapes, and the entities in their answers
        self.widgets = Widgets(self)  # tabs, tables, pagination, filters, dialogs and search boxes on each page
        self.quality = PageQuality(self)  # accessibility, speed and looks of each kind of page: see understanding/page_quality.py
        self.corrections = Corrections(self)  # what a person said about findings: see understanding/corrections.py
        self.repair_first: set[str] = set()  # flows whose exported tests broke, replayed first this visit (run.py, qa repair-tests)
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(llm_usage)')}
        for column in ('prompt_tokens', 'answer_tokens'):  # databases from before these were measured
            if column not in columns:
                self.db.execute(f'ALTER TABLE llm_usage ADD COLUMN {column} INTEGER DEFAULT 0')
        flow_columns = {row['name'] for row in self.db.execute('PRAGMA table_info(learned_flows)')}
        for column in ('expect', 'verdict', 'outcome'):
            if column not in flow_columns:
                self.db.execute(f"ALTER TABLE learned_flows ADD COLUMN {column} TEXT DEFAULT ''")
        if 'support' not in {row['name'] for row in self.db.execute('PRAGMA table_info(flow_needs)')}:
            self.db.execute('ALTER TABLE flow_needs ADD COLUMN support INTEGER DEFAULT 1')
        if 'rules' not in {row['name'] for row in self.db.execute('PRAGMA table_info(site_overview)')}:
            self.db.execute("ALTER TABLE site_overview ADD COLUMN rules TEXT DEFAULT '[]'")
        meaning_columns = {row['name'] for row in self.db.execute('PRAGMA table_info(page_meanings)')}
        for column in ('support', 'doubts'):
            if column not in meaning_columns:
                self.db.execute(f'ALTER TABLE page_meanings ADD COLUMN {column} INTEGER DEFAULT 0')
        if 'intent' not in flow_columns:
            self.db.execute("ALTER TABLE learned_flows ADD COLUMN intent TEXT DEFAULT 'normal'")

    # --- what pages and controls mean --------------------------------------------------------------

    def page_meaning(self, url: str) -> str | None:
        row = self.db.execute('SELECT purpose FROM page_meanings WHERE website = ? AND page = ?', (self.website, page_type_of(url))).fetchone()
        return row['purpose'] if row else None

    def remember_page_meaning(self, url: str, purpose: str) -> None:
        self.db.execute('INSERT OR REPLACE INTO page_meanings VALUES (?, ?, ?, ?, 0, 0)', (self.website, page_type_of(url), purpose, self.run))
        self.db.commit()

    def forget_page_meaning(self, url: str) -> None:
        """What was believed stopped holding, so the next visit asks again."""
        self.db.execute('DELETE FROM page_meanings WHERE website = ? AND page = ?', (self.website, page_type_of(url)))
        self.db.commit()

    def rethink_page(self, url: str) -> None:
        """The reading of this page looks wrong. It's kept until a better one comes, and the next visit asks again."""
        self.db.execute('UPDATE page_meanings SET run = -1 WHERE website = ? AND page = ?', (self.website, page_type_of(url)))
        self.db.commit()

    def weigh_page_meaning(self, page: str, verdict: str) -> bool:
        """A flow planned from this page's meaning worked or didn't, which is evidence for or against the meaning. Returns
        whether the meaning is now more doubted than supported, by at least 2 results, across all visits."""
        column = {'worked': 'support', 'did_not_work': 'doubts'}.get(verdict)
        if column is None:
            return False
        self.db.execute(f'UPDATE page_meanings SET {column} = {column} + 1 WHERE website = ? AND page = ?', (self.website, page))
        self.db.commit()
        row = self.db.execute('SELECT support, doubts FROM page_meanings WHERE website = ? AND page = ?', (self.website, page)).fetchone()
        return bool(row) and row['doubts'] >= 2 and row['doubts'] > row['support']

    def meaning_confidence(self, url: str) -> float | None:
        row = self.db.execute('SELECT support, doubts FROM page_meanings WHERE website = ? AND page = ?', (self.website, page_type_of(url))).fetchone()
        return round(confidence(row['support'], row['doubts']), 2) if row else None

    def needs_rethinking(self, url: str) -> bool:
        row = self.db.execute('SELECT run FROM page_meanings WHERE website = ? AND page = ?', (self.website, page_type_of(url))).fetchone()
        return bool(row) and row['run'] == -1

    def forget_unanswered_pages(self) -> None:
        """Pages the LLM couldn't answer about last time get asked about again."""
        self.db.execute("DELETE FROM page_meanings WHERE website = ? AND purpose = ''", (self.website,))
        self.db.commit()

    def remember_controls_understood(self, controls: list[dict[str, Any]], avoid: set[str] | frozenset[str] = frozenset()) -> None:
        for control in controls:
            component = component_id(control)
            if component:
                self.db.execute(
                    'INSERT INTO controls_understood VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET avoid = MAX(avoid, excluded.avoid)',
                    (self.website, component, int(component in avoid)),
                )
        self.db.commit()

    def controls_not_understood(self, controls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        known = {row['component'] for row in self.db.execute('SELECT component FROM controls_understood WHERE website = ?', (self.website,))}
        return [control for control in controls if component_id(control) not in known]

    def is_avoided(self, component: str) -> bool:
        row = self.db.execute('SELECT avoid FROM controls_understood WHERE website = ? AND component = ?', (self.website, component)).fetchone()
        return bool(row and row['avoid'])

    # --- flows -------------------------------------------------------------------------------------

    def add_flow(self, url: str, goal: str, importance: int, steps: list[dict[str, Any]], source: str, expect: str = '', intent: str = 'normal', outcome: str = '') -> bool:
        """Returns whether this flow is new. One control alone is one flow, whichever page it was seen on, so a menu isn't repeated per page."""
        flow_id = flow_id_of(url, steps)
        added = self.db.execute(
            'INSERT OR IGNORE INTO learned_flows (website, id, page, url, goal, importance, steps, source, expect, intent, outcome) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (self.website, flow_id, page_type_of(url), url, goal[:200], max(1, min(5, importance)), json.dumps(steps), source, expect, intent, outcome),
        ).rowcount
        self.db.commit()
        return bool(added)

    def flows(self, status: str | None = None) -> list[LearnedFlow]:
        sql = 'SELECT * FROM learned_flows WHERE website = ?' + (' AND status = ?' if status else '')
        rows = self.db.execute(sql, (self.website, *([status] if status else []))).fetchall()
        return [LearnedFlow(**{**{k: row[k] for k in row.keys() if k != 'website'}, 'steps': json.loads(row['steps'])}) for row in rows]

    def only_reopens_known_pages(self, flow: LearnedFlow, any_source: bool = False) -> bool:
        """A link nobody ranked, to a kind of page already opened, teaches nothing: the 2nd of 24 product links, say. With
        any_source, an LLM's "navigate to the sign-in page" too: it still runs, after what teaches more."""
        if (flow.source != 'structure' and not any_source) or len(flow.steps) != 1:
            return False
        links = self.edges_from(flow.steps[0]['component'], LINKS_TO)
        return bool(links) and all((self.node(link['dst']) or {'props': {}})['props'].get('opened') for link in links)

    def flow_results_on(self, url: str, limit: int) -> list[tuple[str, str, str]]:
        return [(row['goal'], row['last_result'], row['verdict']) for row in self.db.execute(
            "SELECT goal, last_result, verdict FROM learned_flows WHERE website = ? AND page = ? AND status = 'done' ORDER BY last_run DESC, importance DESC LIMIT ?",
            (self.website, page_type_of(url), limit),
        )]

    def finish_flow(self, flow: LearnedFlow, status: str, result: str, failed: bool = False, verdict: str = '') -> None:
        failures = flow.failures + 1 if failed else 0
        if failures >= MAX_FAILURES:
            status = DROPPED
        self.db.execute(
            'UPDATE learned_flows SET status = ?, failures = ?, times_done = times_done + ?, last_run = ?, last_result = ?, verdict = ? WHERE website = ? AND id = ?',
            (status, failures, int(status == DONE), self.run, result[:300], verdict, self.website, flow.id),
        )
        self.db.commit()

    # --- what a flow depends on, learned from evidence ------------------------------------------------

    def note_failure(self, flow: LearnedFlow, done_before: list[str]) -> None:
        """What this browser session had done when the flow failed. If it works later, the difference is what it needed."""
        self.db.execute(
            'INSERT INTO flow_needs (website, flow, failed_after) VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET failed_after = excluded.failed_after',
            (self.website, flow.id, json.dumps(done_before)),
        )
        self.db.commit()

    def note_success(self, flow: LearnedFlow, done_before: list[str]) -> bool:
        """Failed after one set of flows, worked after another: what it gained in between is what it needs, like an item in a cart.
        Each new observation keeps only what both agree on, so an unrelated flow drops out. One observation is only a guess: the
        need counts as confirmed once seen twice. Returns whether this was such an observation."""
        row = self.db.execute('SELECT needs, failed_after, support FROM flow_needs WHERE website = ? AND flow = ?', (self.website, flow.id)).fetchone()
        if not row or row['failed_after'] is None:
            return False
        # ponytail: the most recent flows only, which misses a need done long before; intersecting observations narrows it either way
        gained = [f for f in reversed(done_before) if f not in json.loads(row['failed_after']) and f != flow.id][:MAX_NEEDS]
        known = json.loads(row['needs'])
        agreed = [f for f in known if f in gained]
        needs, support = (agreed, (row['support'] or 1) + 1) if agreed else (gained, 1)
        self.db.execute('UPDATE flow_needs SET needs = ?, failed_after = NULL, support = ? WHERE website = ? AND flow = ?', (json.dumps(needs), support, self.website, flow.id))
        self.db.commit()
        return True

    def weigh_needs(self, flow: LearnedFlow, held: bool) -> None:
        """Its needs ran first: working again confirms them, failing anyway weakens them, and at nothing left they're dropped."""
        self.db.execute('UPDATE flow_needs SET support = support + ? WHERE website = ? AND flow = ?', (1 if held else -1, self.website, flow.id))
        self.db.execute("UPDATE flow_needs SET needs = '[]', support = 1 WHERE website = ? AND flow = ? AND support <= 0", (self.website, flow.id))
        self.db.commit()

    def needs_support(self, flow_id: str) -> int:
        row = self.db.execute('SELECT support FROM flow_needs WHERE website = ? AND flow = ?', (self.website, flow_id)).fetchone()
        return row['support'] if row else 0

    def needs_of(self, flow_id: str) -> list[str]:
        row = self.db.execute('SELECT needs FROM flow_needs WHERE website = ? AND flow = ?', (self.website, flow_id)).fetchone()
        return json.loads(row['needs']) if row else []

    # --- beliefs revised from results ----------------------------------------------------------------

    def revise_from_verdict(self, flow: LearnedFlow, verdict: str, taught: int = 0) -> None:
        """Importance follows results: a flow that revealed something new moves up, as there's likely more behind it, and one
        that failed twice in a row is confirmed, so it stops taking turns from what hasn't been tried."""
        change = 1 if taught else -1 if verdict == 'did_not_work' and flow.verdict == 'did_not_work' else 0
        if change:
            self.db.execute('UPDATE learned_flows SET importance = MAX(1, MIN(5, importance + ?)) WHERE website = ? AND id = ?', (change, self.website, flow.id))
            self.db.commit()

    def remember_overview(self, purpose: str, journeys: list[str], questions: list[str], rules: list[str] | tuple[str, ...] = ()) -> None:
        self.db.execute(
            'INSERT OR REPLACE INTO site_overview VALUES (?, ?, ?, ?, ?, ?, ?)',
            (self.website, self.run, purpose, json.dumps(journeys), json.dumps(questions), self._evidence_fingerprint(), json.dumps(list(rules))),
        )
        self.db.commit()

    def overview_is_stale(self) -> bool:
        """Only a change in what the evidence says redraws the picture. New relationships come every run on a real site, and asking
        after each would keep the LLM busy forever."""
        row = self.db.execute('SELECT evidence FROM site_overview WHERE website = ?', (self.website,)).fetchone()
        return row is None or row['evidence'] != self._evidence_fingerprint()

    def _evidence_fingerprint(self) -> str:
        # Facts only: which pages mean what, which flows worked or not, what needs what. A result's wording changes on every replay
        facts = [*self.db.execute("SELECT page, purpose FROM page_meanings WHERE website = ? AND purpose != ''", (self.website,)).fetchall()]
        facts += [(f.id, f.verdict, f.status == NEEDS_LOGIN, *self.needs_of(f.id), *self.state.of(f.id).requires) for f in self.flows()
                  if f.verdict in ('worked', 'did_not_work') or f.status == NEEDS_LOGIN]
        return hashlib.sha256(repr(sorted(tuple(f) for f in facts)).encode()).hexdigest()[:16]

    def overview(self) -> dict[str, Any] | None:
        row = self.db.execute('SELECT * FROM site_overview WHERE website = ?', (self.website,)).fetchone()
        return (
            {
                'run': row['run'],
                'purpose': row['purpose'],
                'journeys': json.loads(row['journeys']),
                'questions': json.loads(row['questions']),
                'rules': json.loads(row['rules'] or '[]'),
            }
            if row
            else None
        )

    def site_summary(self) -> list[str]:
        """The site as a whole, rebuilt from evidence after every run: what it is, what works, what doesn't, and what depends on what."""
        overview = self.overview()
        lines = self._evidence_lines()
        if overview:
            lines.insert(0, f"The site as a whole (after run {overview['run']}): {overview['purpose'][:200]}")
            lines += [f'Main journey: {j[:150]}' for j in overview['journeys'][:4]]
            lines += [f'Business rule: {r[:150]}' for r in overview['rules'][:6]]
            lines += [f'Open question: {q[:150]}' for q in overview['questions'][:4]]
        lines += self.experiments.summary({f.id: f.goal for f in self.flows()})
        lines += self.field_rules.summary(
            {n['id']: n['name'] for n in self.db.execute("SELECT id, name FROM nodes WHERE website = ? AND type = 'component'", (self.website,))}
        )
        lines += self.test_data.summary()
        lines += self.data_checks.summary({f.id: f.goal for f in self.flows()})
        lines += self.journeys.summary({f.id: f.goal for f in self.flows()})
        lines += self.dependencies.summary({f.id: f.goal for f in self.flows()})
        lines += self.api.summary()
        lines += self.widgets.summary()
        lines += self.observations.summary(
            {n['id']: n['name'] for n in self.db.execute("SELECT id, name FROM nodes WHERE website = ? AND type = 'component'", (self.website,))}
        )
        return lines

    def _evidence_lines(self) -> list[str]:
        purposes = dict(self.db.execute("SELECT page, purpose FROM page_meanings WHERE website = ? AND purpose != ''", (self.website,)).fetchall())
        flows = self.flows()
        by_id = {f.id: f for f in flows}
        lines = [f"Pages understood: {len(purposes)}" + (f". Front page: {purposes['/'][:150]}" if purposes.get('/') else '')]
        worked = sorted((f for f in flows if f.verdict == 'worked'), key=lambda f: -f.importance)
        broken = sorted((f for f in flows if f.verdict == 'did_not_work'), key=lambda f: -f.importance)
        login = sorted({f.page for f in flows if f.status == NEEDS_LOGIN})
        lines += [f'Works: {f.page} {f.goal[:80]}' for f in worked[:8]]
        lines += [f'Did not work (check by hand): {f.page} {f.goal[:80]} => {f.last_result[:80]}' for f in broken[:8]]
        lines += [f'Needs a login: {page}' for page in login]
        for f in flows:
            needs = [by_id[n].goal[:50] for n in self.needs_of(f.id) if n in by_id]
            if needs:
                support = self.needs_support(f.id)
                seen = f'seen {support} times' if support >= CONFIRMED_NEEDS else 'seen once, not confirmed'
                lines.append(f"Order learned ({seen}): {f.goal[:50]} works only after {'; '.join(needs)}")
        lines += self.state.summary({f.id: f.goal for f in flows})
        lines += self.entities.summary()
        return lines

    def reopen_blocked_flows(self) -> None:
        """Forms are now allowed, so flows that stopped at a submit button may go ahead. Anything else refused stays refused."""
        self.db.execute(
            "UPDATE learned_flows SET status = ? WHERE website = ? AND status = ? AND last_result LIKE '%AMBIGUOUS_SUBMISSION%'",
            (TODO, self.website, BLOCKED),
        )
        self.db.commit()

    # --- text on pages ------------------------------------------------------------------------------

    def see_texts(self, url: str, items: list[dict[str, str]]) -> None:
        """Headings, paragraphs and labels as nodes linked to their page. Numbers are masked, so a price that changes stays one node."""
        page = f'{PAGE}:{page_type_of(url)}'
        for item in items:
            key = hashlib.sha256(re.sub(r'\d+', '#', item['text'].lower()).encode()).hexdigest()[:16]
            node = f'{TEXT}:{key}'
            self.db.execute(
                'INSERT INTO nodes (id, website, type, name, props, first_run, last_run) VALUES (?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT DO UPDATE SET name = excluded.name, last_run = excluded.last_run, times_seen = times_seen + 1',
                (node, self.website, TEXT, item['text'], json.dumps({'tag': item['tag']}), self.run, self.run),
            )
            # Written directly, because text being on a page isn't a relationship learned from an action
            self.db.execute(
                'INSERT INTO edges (website, src, relation, dst, support, first_run, last_run) VALUES (?, ?, ?, ?, 1, ?, ?) '
                'ON CONFLICT DO UPDATE SET support = support + 1, last_run = excluded.last_run',
                (self.website, page, HAS_TEXT, node, self.run, self.run),
            )
        self.db.commit()

    def texts_on(self, url: str) -> list[str]:
        return [
            row['name']
            for row in self.db.execute(
                'SELECT n.name FROM edges e JOIN nodes n ON n.website = e.website AND n.id = e.dst WHERE e.website = ? AND e.src = ? AND e.relation = ?',
                (self.website, f'{PAGE}:{page_type_of(url)}', HAS_TEXT),
            )
        ]

    # --- locators ----------------------------------------------------------------------------------

    def save_locators(self, controls: list[dict[str, Any]]) -> None:
        for control in controls:
            component = component_id(control)
            for locator in locators_of(control) if component else []:
                self.db.execute(
                    'INSERT INTO control_locators (website, component, locator) VALUES (?, ?, ?) ON CONFLICT DO NOTHING',
                    (self.website, component, locator),
                )
        self.db.commit()

    def ranked_locators(self, component: str) -> list[str]:
        """Those that have kept working come first."""
        return [
            row['locator']
            for row in self.db.execute(
                'SELECT locator FROM control_locators WHERE website = ? AND component = ? ORDER BY works - fails DESC, rowid',
                (self.website, component),
            )
        ]

    def locator_result(self, component: str, locator: str, worked: bool) -> None:
        self.db.execute(
            f"UPDATE control_locators SET {'works = works + 1' if worked else 'fails = fails + 1'} WHERE website = ? AND component = ? AND locator = ?",
            (self.website, component, locator),
        )
        self.db.commit()

    def link_moved_control(self, component: str, control: dict[str, Any]) -> None:
        """A saved control now looks different: what it looks like now finds it next time, without asking the LLM."""
        for locator in locators_of(control):
            self.db.execute(
                'INSERT INTO control_locators (website, component, locator, works) VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE SET works = works + 1',
                (self.website, component, locator),
            )
        self.db.commit()

    # --- measuring ---------------------------------------------------------------------------------

    def record_llm_call(self, purpose: str, seconds: float, succeeded: bool, prompt_tokens: int = 0, answer_tokens: int = 0) -> None:
        self.db.execute(
            'INSERT INTO llm_usage VALUES (?, ?, ?, ?, ?, ?, ?)',
            (self.website, self.run, purpose, round(seconds, 2), int(succeeded), prompt_tokens, answer_tokens),
        )
        self.db.commit()

    def record_prompt(self, purpose: str, prompt: str, answer: str) -> None:
        """Exactly what the LLM saw and said, so a bad decision can be traced to its cause."""
        self.db.execute('INSERT INTO llm_prompts VALUES (?, ?, ?, ?, ?)', (self.website, self.run, purpose, prompt, answer))
        self.db.commit()

    def prompts_report(self) -> str:
        rows = self.db.execute('SELECT * FROM llm_prompts WHERE website = ? ORDER BY rowid', (self.website,)).fetchall()
        return (
            '\n\n'.join(f"# Run {r['run']}: {r['purpose']}\n\n```text\n{r['prompt']}\n```\n\nAnswer:\n\n```json\n{r['answer']}\n```" for r in rows)
            + '\n'
        )

    def record_check(self, page: str, flow: LearnedFlow, check: dict[str, Any], before_normal_flow: bool) -> None:
        """The state just before a control was used, written whatever the agent went on to do, so the score can't flatter it."""
        self.db.execute(
            'INSERT INTO discipline_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                self.website,
                self.run,
                page,
                flow.goal[:120],
                flow.intent,
                check['control'],
                int(check['submit_type']),
                check['fields'],
                json.dumps(check['empty_fields']),
                int(check['page_ready']),
                int(check['control_ready']),
                int(before_normal_flow),
                check.get('unreadable', 0),
            ),
        )
        self.db.commit()

    def discipline(self) -> dict[str, Any]:
        """Mistakes that must be 0 on every site, however good everything else looks."""
        count = lambda where: self.db.execute(f'SELECT COUNT(*) FROM discipline_log WHERE website = ? AND {where}', (self.website,)).fetchone()[0]
        return {
            'checks': count('1'),
            'submits': count('submit_type = 1'),
            'negative_submits': count("submit_type = 1 AND intent = 'negative'"),
            'submitted_with_empty_fields': count("submit_type = 1 AND intent = 'normal' AND empty_fields != '[]'"),
            'used_before_page_ready': count('page_ready = 0'),
            'used_before_control_ready': count('control_ready = 0'),
            'could_not_read': self.db.execute(
                'SELECT COALESCE(SUM(unreadable), 0) FROM discipline_log WHERE website = ?', (self.website,)
            ).fetchone()[0],
            'negative_before_normal': count("intent = 'negative' AND submit_type = 1 AND before_normal_flow = 1"),
        }

    def note_coverage_gap(self, page: str, why: str) -> bool:
        """Something on a page the agents may not or cannot test, said once per page and reason, for the client to open up, like
        a CAPTCHA. Gives whether it is new."""
        key = f'{COVERAGE_GAP}{page}:{why[:80]}'
        if self.recall_answer(key) is not None:
            return False
        self.remember_answer(key, f'{page}: {why}')
        return True

    def coverage_gaps(self) -> list[str]:
        rows = self.db.execute(
            'SELECT answer FROM answers WHERE website = ? AND key LIKE ? ORDER BY key', (self.website, COVERAGE_GAP + '%')
        ).fetchall()
        return [row['answer'] for row in rows]

    def coverage(self) -> dict[str, int]:
        """How much of what was seen has been tried. Low coverage means the agent remembers pages it never really tested."""
        count = lambda where: self.db.execute(
            f"SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'component' AND {where}", (self.website,)
        ).fetchone()[0]
        pages = lambda where: self.db.execute(
            f"SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'page' AND {where}", (self.website,)
        ).fetchone()[0]
        return {
            'controls_seen': count('1'),
            'controls_tried': count("json_extract(props, '$.tried') > 0"),
            'controls_blocked': count("json_extract(props, '$.blocked') = 1"),
            'pages_known': pages('1'),
            'pages_opened': pages("json_extract(props, '$.opened') = 1"),
            **self._kinds_coverage(),
            **self.templates.coverage({f.page for f in self.flows() if f.times_done}),
        }

    def _kinds_coverage(self) -> dict[str, int]:
        """Kinds of component seen in flows against kinds used: a second measure of how much of what the site can do was explored."""
        flows = self.flows()
        kinds = self.widgets.kinds_of(flows)
        tried = {kinds.get(s.get('component') or '') for f in flows if f.times_done for s in f.steps}
        return {'component_kinds_seen': len(set(kinds.values())), 'component_kinds_tried': len(tried & set(kinds.values()))}

    def count_activity(self, activity: str) -> None:
        self.db.execute(
            'INSERT INTO run_activity VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE SET times = times + 1',
            (self.website, self.run, activity),
        )
        self.db.commit()

    def learning_by_run(self) -> list[dict[str, Any]]:
        """Each run's work and LLM use. Calls falling while knowledge rises is the point of this agent."""
        rows = []
        for run in self.run_history():
            calls = self.db.execute(
                'SELECT COUNT(*) AS calls, COALESCE(SUM(seconds), 0) AS seconds, COALESCE(SUM(prompt_tokens + answer_tokens), 0) AS tokens FROM llm_usage WHERE website = ? AND run = ?',
                (self.website, run['run']),
            ).fetchone()
            activity = {
                r['activity']: r['times']
                for r in self.db.execute('SELECT activity, times FROM run_activity WHERE website = ? AND run = ?', (self.website, run['run']))
            }
            rows.append(
                {
                    'run': run['run'],
                    'actions': run['actions'],
                    'llm_calls': calls['calls'],
                    'llm_seconds': round(calls['seconds'], 1),
                    'new_flows_tried': activity.get('new_flow', 0),
                    'known_flows_replayed': activity.get('replayed_flow', 0),
                    'controls_found_again': activity.get('control_found_again', 0),
                    'surprises': run['surprises'],
                    'new_relationships': run['new_edges'],
                    'llm_tokens': calls['tokens'],
                    'llm_steps_used': activity.get('llm_step_used', 0),
                    'llm_steps_corrected': activity.get('llm_step_corrected', 0),
                    'llm_steps_dropped': activity.get('llm_step_dropped', 0),
                    # Falling calls are good only while learning goes on. Calls per new relationship rising means asking without learning
                    'llm_calls_per_new_relationship': round(calls['calls'] / run['new_edges'], 2)
                    if run['new_edges']
                    else (None if calls['calls'] else 0),
                }
            )
        return rows

    def learning_report(self) -> str:
        """The agent's own view first, then everything the graph knows."""
        lines = [
            '# What the site is, as learned so far',
            '',
            *[f'- {line}' for line in self.site_summary()],
            f'- Coverage: {self.coverage()}',
            '',
            '# How much the agent still needs the LLM',
            '',
            '| Run | Actions | LLM calls | LLM seconds | New flows tried | Known flows replayed | Controls found again | Surprises | New relationships '
            '| LLM tokens | LLM steps used | Corrected | Dropped | Calls per new relationship |',
            '| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |',
            *['| ' + ' | '.join(str(v) for v in row.values()) + ' |' for row in self.learning_by_run()],
            '',
            '## Learned flows',
            '| Importance | Status | Verdict | Expected | Page | Goal | Last result |',
            '| :--- | :--- | :--- | :--- | :--- | :--- | :--- |',
            *[
                f'| {f.importance} | {f.status} | {f.verdict} | {f.expect} {f.outcome} | {f.page} | {f.goal[:80]} | {f.last_result[:80]} |'.replace(
                    '\n', ' '
                )
                for f in sorted(self.flows(), key=lambda f: -f.importance)
            ],
            '',
        ]
        return '\n'.join(lines) + '\n' + self.report()
