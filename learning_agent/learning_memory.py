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

from browser_use.knowledge.memory_graph import HAS_TEXT, LINKS_TO, PAGE, TEXT, SiteMemory, component_id, page_type_of
from browser_use.learning_agent.control_locators import locators_of

TODO, DONE, BLOCKED, DROPPED, NEEDS_LOGIN = 'todo', 'done', 'blocked', 'dropped', 'needs_login'
MAX_FAILURES = 3

LEARNING_SCHEMA = """
CREATE TABLE IF NOT EXISTS page_meanings (website TEXT, page TEXT, purpose TEXT, run INTEGER, PRIMARY KEY (website, page));
CREATE TABLE IF NOT EXISTS controls_understood (website TEXT, component TEXT, avoid INTEGER DEFAULT 0, PRIMARY KEY (website, component));
CREATE TABLE IF NOT EXISTS learned_flows (
    website TEXT, id TEXT, page TEXT, url TEXT, goal TEXT, importance INTEGER, steps TEXT, source TEXT, status TEXT DEFAULT 'todo',
    failures INTEGER DEFAULT 0, times_done INTEGER DEFAULT 0, last_run INTEGER DEFAULT 0, last_result TEXT DEFAULT '',
    expect TEXT DEFAULT '', verdict TEXT DEFAULT '', intent TEXT DEFAULT 'normal', PRIMARY KEY (website, id)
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


class LearningMemory(SiteMemory):
    def __init__(self, storage_dir: Any, website: str, read_only: bool = False):
        super().__init__(storage_dir, website, read_only)
        self.db.executescript(LEARNING_SCHEMA)
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(llm_usage)')}
        for column in ('prompt_tokens', 'answer_tokens'):  # databases from before these were measured
            if column not in columns:
                self.db.execute(f'ALTER TABLE llm_usage ADD COLUMN {column} INTEGER DEFAULT 0')
        flow_columns = {row['name'] for row in self.db.execute('PRAGMA table_info(learned_flows)')}
        for column in ('expect', 'verdict'):
            if column not in flow_columns:
                self.db.execute(f"ALTER TABLE learned_flows ADD COLUMN {column} TEXT DEFAULT ''")
        if 'intent' not in flow_columns:
            self.db.execute("ALTER TABLE learned_flows ADD COLUMN intent TEXT DEFAULT 'normal'")

    # --- what pages and controls mean --------------------------------------------------------------

    def page_meaning(self, url: str) -> str | None:
        row = self.db.execute('SELECT purpose FROM page_meanings WHERE website = ? AND page = ?', (self.website, page_type_of(url))).fetchone()
        return row['purpose'] if row else None

    def remember_page_meaning(self, url: str, purpose: str) -> None:
        self.db.execute('INSERT OR REPLACE INTO page_meanings VALUES (?, ?, ?, ?)', (self.website, page_type_of(url), purpose, self.run))
        self.db.commit()

    def forget_page_meaning(self, url: str) -> None:
        """What was believed stopped holding, so the next visit asks again."""
        self.db.execute('DELETE FROM page_meanings WHERE website = ? AND page = ?', (self.website, page_type_of(url)))
        self.db.commit()

    def forget_unanswered_pages(self) -> None:
        """Pages the LLM couldn't answer about last time get asked about again."""
        self.db.execute("DELETE FROM page_meanings WHERE website = ? AND purpose = ''", (self.website,))
        self.db.commit()

    def remember_controls_understood(self, controls: list[dict[str, Any]], avoid: set[str] = frozenset()) -> None:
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

    def add_flow(self, url: str, goal: str, importance: int, steps: list[dict[str, Any]], source: str, expect: str = '', intent: str = 'normal') -> bool:
        """Returns whether this flow is new. One control alone is one flow, whichever page it was seen on, so a menu isn't repeated per page."""
        identity = [(s['component'], s.get('action') or '', s.get('value') or '') for s in steps]
        scope = '' if len(steps) == 1 and steps[0]['component'] and not steps[0].get('value') else page_type_of(url)
        flow_id = hashlib.sha256(repr((scope, identity)).encode()).hexdigest()[:16]
        added = self.db.execute(
            'INSERT OR IGNORE INTO learned_flows (website, id, page, url, goal, importance, steps, source, expect, intent) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (self.website, flow_id, page_type_of(url), url, goal[:200], max(1, min(5, importance)), json.dumps(steps), source, expect, intent),
        ).rowcount
        self.db.commit()
        return bool(added)

    def flows(self, status: str | None = None) -> list[LearnedFlow]:
        sql = 'SELECT * FROM learned_flows WHERE website = ?' + (' AND status = ?' if status else '')
        rows = self.db.execute(sql, (self.website, *([status] if status else []))).fetchall()
        return [LearnedFlow(**{**{k: row[k] for k in row.keys() if k != 'website'}, 'steps': json.loads(row['steps'])}) for row in rows]

    def only_reopens_known_pages(self, flow: LearnedFlow) -> bool:
        """A link nobody ranked, to a kind of page already opened, teaches nothing: the 2nd of 24 product links, say."""
        if flow.source != 'structure' or len(flow.steps) != 1:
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

    def reopen_blocked_flows(self) -> None:
        """Forms are now allowed, so flows that stopped at a submit button may go ahead. Anything else refused stays refused."""
        self.db.execute(
            "UPDATE learned_flows SET status = ? WHERE website = ? AND status = ? AND last_result LIKE '%AMBIGUOUS_SUBMISSION%'", (TODO, self.website, BLOCKED),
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
        return [row['name'] for row in self.db.execute(
            'SELECT n.name FROM edges e JOIN nodes n ON n.website = e.website AND n.id = e.dst WHERE e.website = ? AND e.src = ? AND e.relation = ?',
            (self.website, f'{PAGE}:{page_type_of(url)}', HAS_TEXT),
        )]

    # --- locators ----------------------------------------------------------------------------------

    def save_locators(self, controls: list[dict[str, Any]]) -> None:
        for control in controls:
            component = component_id(control)
            for locator in locators_of(control) if component else []:
                self.db.execute(
                    'INSERT INTO control_locators (website, component, locator) VALUES (?, ?, ?) ON CONFLICT DO NOTHING', (self.website, component, locator),
                )
        self.db.commit()

    def ranked_locators(self, component: str) -> list[str]:
        """Those that have kept working come first."""
        return [row['locator'] for row in self.db.execute(
            'SELECT locator FROM control_locators WHERE website = ? AND component = ? ORDER BY works - fails DESC, rowid', (self.website, component),
        )]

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
        self.db.execute('INSERT INTO llm_usage VALUES (?, ?, ?, ?, ?, ?, ?)', (self.website, self.run, purpose, round(seconds, 2), int(succeeded), prompt_tokens, answer_tokens))
        self.db.commit()

    def record_prompt(self, purpose: str, prompt: str, answer: str) -> None:
        """Exactly what the LLM saw and said, so a bad decision can be traced to its cause."""
        self.db.execute('INSERT INTO llm_prompts VALUES (?, ?, ?, ?, ?)', (self.website, self.run, purpose, prompt, answer))
        self.db.commit()

    def prompts_report(self) -> str:
        rows = self.db.execute('SELECT * FROM llm_prompts WHERE website = ? ORDER BY rowid', (self.website,)).fetchall()
        return '\n\n'.join(f"# Run {r['run']}: {r['purpose']}\n\n```text\n{r['prompt']}\n```\n\nAnswer:\n\n```json\n{r['answer']}\n```" for r in rows) + '\n'

    def record_check(self, page: str, flow: LearnedFlow, check: dict[str, Any], before_normal_flow: bool) -> None:
        """The state just before a control was used, written whatever the agent went on to do, so the score can't flatter it."""
        self.db.execute(
            'INSERT INTO discipline_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (self.website, self.run, page, flow.goal[:120], flow.intent, check['control'], int(check['submit_type']), check['fields'], json.dumps(check['empty_fields']),
             int(check['page_ready']), int(check['control_ready']), int(before_normal_flow), check.get('unreadable', 0)),
        )
        self.db.commit()

    def discipline(self) -> dict[str, Any]:
        """Mistakes that must be 0 on every site, however good everything else looks."""
        count = lambda where: self.db.execute(f'SELECT COUNT(*) FROM discipline_log WHERE website = ? AND {where}', (self.website,)).fetchone()[0]
        return {
            'checks': count('1'), 'submits': count('submit_type = 1'), 'negative_submits': count("submit_type = 1 AND intent = 'negative'"),
            'submitted_with_empty_fields': count("submit_type = 1 AND intent = 'normal' AND empty_fields != '[]'"),
            'used_before_page_ready': count('page_ready = 0'), 'used_before_control_ready': count('control_ready = 0'),
            'could_not_read': self.db.execute('SELECT COALESCE(SUM(unreadable), 0) FROM discipline_log WHERE website = ?', (self.website,)).fetchone()[0],
            'negative_before_normal': count("intent = 'negative' AND submit_type = 1 AND before_normal_flow = 1"),
        }

    def count_activity(self, activity: str) -> None:
        self.db.execute(
            'INSERT INTO run_activity VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE SET times = times + 1', (self.website, self.run, activity),
        )
        self.db.commit()

    def learning_by_run(self) -> list[dict[str, Any]]:
        """Each run's work and LLM use. Calls falling while knowledge rises is the point of this agent."""
        rows = []
        for run in self.run_history():
            calls = self.db.execute(
                'SELECT COUNT(*) AS calls, COALESCE(SUM(seconds), 0) AS seconds, COALESCE(SUM(prompt_tokens + answer_tokens), 0) AS tokens FROM llm_usage WHERE website = ? AND run = ?', (self.website, run['run']),
            ).fetchone()
            activity = {r['activity']: r['times'] for r in self.db.execute('SELECT activity, times FROM run_activity WHERE website = ? AND run = ?', (self.website, run['run']))}
            rows.append({
                'run': run['run'], 'actions': run['actions'], 'llm_calls': calls['calls'], 'llm_seconds': round(calls['seconds'], 1),
                'new_flows_tried': activity.get('new_flow', 0), 'known_flows_replayed': activity.get('replayed_flow', 0),
                'controls_found_again': activity.get('control_found_again', 0), 'surprises': run['surprises'], 'new_relationships': run['new_edges'],
                'llm_tokens': calls['tokens'], 'llm_steps_used': activity.get('llm_step_used', 0), 'llm_steps_corrected': activity.get('llm_step_corrected', 0),
                'llm_steps_dropped': activity.get('llm_step_dropped', 0),
            })
        return rows

    def learning_report(self) -> str:
        """The agent's own view first, then everything the graph knows."""
        lines = [
            '# How much the agent still needs the LLM', '',
            '| Run | Actions | LLM calls | LLM seconds | New flows tried | Known flows replayed | Controls found again | Surprises | New relationships | LLM tokens | LLM steps used | Corrected | Dropped |',
            '| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |',
            *['| ' + ' | '.join(str(v) for v in row.values()) + ' |' for row in self.learning_by_run()], '',
            '## Learned flows', '| Importance | Status | Verdict | Expected | Page | Goal | Last result |', '| :--- | :--- | :--- | :--- | :--- | :--- | :--- |',
            *[f'| {f.importance} | {f.status} | {f.verdict} | {f.expect} | {f.page} | {f.goal[:80]} | {f.last_result[:80]} |'.replace('\n', ' ') for f in sorted(self.flows(), key=lambda f: -f.importance)], '',
        ]
        return '\n'.join(lines) + '\n' + self.report()
