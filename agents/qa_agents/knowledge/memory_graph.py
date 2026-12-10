"""
What the agents know about a site, kept across every run.

A property graph stored in SQLite. Nodes are the things on a site: pages, components, messages and
APIs. Edges are relationships learned by watching what actually happens, such as a component that
REVEALS another or LEADS_TO a page. Every edge counts how often it held and how often it didn't, so
knowledge gets firmer with repetition, and a site that changes shows up as a contradiction.

Nothing here is specific to a kind of site, and no other agent has to know how it is stored.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import networkx as nx

PAGE, COMPONENT, MESSAGE, API, TEXT = 'page', 'component', 'message', 'api', 'text'
HAS_TEXT = 'HAS_TEXT'
CONTAINS, LINKS_TO, LEADS_TO, REVEALS, HIDES, NO_EFFECT, SHOWS, CALLS, FAILED = (
    'CONTAINS', 'LINKS_TO', 'LEADS_TO', 'REVEALS', 'HIDES', 'NO_EFFECT', 'SHOWS', 'CALLS', 'FAILED',
)
MAX_CHANGES_PER_ACTION = 40  # a page swap changes everything, and that isn't a relationship worth keeping
FIRM = 0.75  # how sure an edge must be before its failing to hold counts as a surprise

_ID_SEGMENT = re.compile(r'^(\d+|[0-9a-f]{8,}|[0-9a-f-]{32,36}|(?=.*\d)[0-9a-z]{16,}|.*[-_]\d+)$', re.IGNORECASE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT, website TEXT, type TEXT, name TEXT, props TEXT NOT NULL DEFAULT '{}',
    first_run INTEGER, last_run INTEGER, times_seen INTEGER DEFAULT 1, PRIMARY KEY (website, id)
);
CREATE TABLE IF NOT EXISTS edges (
    website TEXT, src TEXT, relation TEXT, dst TEXT, support INTEGER DEFAULT 0, contradict INTEGER DEFAULT 0,
    first_run INTEGER, last_run INTEGER, props TEXT NOT NULL DEFAULT '{}', PRIMARY KEY (website, src, relation, dst)
);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges (website, dst, relation);
CREATE INDEX IF NOT EXISTS idx_nodes_type ON nodes (website, type);
CREATE TABLE IF NOT EXISTS runs (
    website TEXT, run INTEGER, started TEXT, ended TEXT, actions INTEGER DEFAULT 0, new_nodes INTEGER DEFAULT 0,
    new_edges INTEGER DEFAULT 0, surprises INTEGER DEFAULT 0, PRIMARY KEY (website, run)
);
CREATE TABLE IF NOT EXISTS surprises (website TEXT, run INTEGER, component TEXT, expected TEXT, actual TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS answers (website TEXT, key TEXT, answer TEXT, PRIMARY KEY (website, key));
CREATE TABLE IF NOT EXISTS actions (
    website TEXT, run INTEGER, seq INTEGER, page TEXT, component TEXT, name TEXT, action TEXT, outcome TEXT, messages TEXT
);
CREATE INDEX IF NOT EXISTS idx_actions_run ON actions (website, run, seq);
CREATE TABLE IF NOT EXISTS missions_done (website TEXT, flow TEXT, run INTEGER, PRIMARY KEY (website, flow));
CREATE TABLE IF NOT EXISTS understanding (website TEXT PRIMARY KEY, purpose TEXT, main_flows TEXT, run INTEGER);
"""


def page_type_of(url_or_path: str) -> str:
    """/product/12 and /product/99 are one kind of page: /product/{id}."""
    path = urlsplit(url_or_path).path or '/'
    # A ;parameter on a path segment, like ;jsessionid=3D51, is the URL standard's place for session state, not another page
    segments = [p.split(';')[0] for p in path.split('/')]
    parts = ['{id}' if _ID_SEGMENT.match(p) else p for p in segments if p]
    return '/' + '/'.join(parts)


def _without_fragment(url: str) -> str:
    return url.split('#')[0].rstrip('/')


def component_name(meta: dict[str, Any]) -> str:
    """What identifies a control across renders and pages. Indexes change, so they can't be used."""
    attrs = meta.get('attributes') or {}
    for value in (meta.get('ax_name'), meta.get('label'), meta.get('text_content'), attrs.get('aria-label'), attrs.get('data-test'), attrs.get('id'), attrs.get('name')):
        text = ' '.join(str(value or '').split())
        if text:
            return text[:80]
    return ''


def component_id(meta: dict[str, Any]) -> str | None:
    """The same control on many pages, like a menu, is one component, so what's learned applies everywhere."""
    name = component_name(meta)
    if not name:
        return None
    tag = str(meta.get('tag_name') or '').lower()
    attrs = meta.get('attributes') or {}
    # Names can arrive late or change with the content, so what the page's authors made stable comes first
    stable = attrs.get('id') or attrs.get('data-test') or attrs.get('data-testid')
    # A field belongs to the form that sends it, when the reader knows it: one #email in sign-up and sign-in is two fields
    scope = f"@{meta['scope']}" if meta.get('scope') else ''
    if stable and not _ID_SEGMENT.match(str(stable)):
        return f'{COMPONENT}:{tag}:#{stable}{scope}'
    href = attrs.get('href')
    target = page_type_of(str(href)) if isinstance(href, str) and href and not href.startswith(('#', 'javascript:', 'mailto:', 'tel:')) else ''
    return f'{COMPONENT}:{tag}:{name.lower()}:{target}{scope}'


DECLARED = ('maxlength', 'minlength', 'min', 'max', 'pattern')


def declared(meta: dict[str, Any]) -> dict[str, Any]:
    """What a field's own HTML says it must hold: the site's declared constraints, the first oracle after the server's answer.
    ponytail: only ever added, never cleared; a site dropping `required` later keeps it here until the node is forgotten."""
    attrs = meta.get('attributes') or {}
    found: dict[str, Any] = {k: str(attrs[k]) for k in DECLARED if attrs.get(k) not in (None, '')}
    if 'required' in attrs or str(attrs.get('aria-required')).lower() == 'true':
        found['required'] = True
    return found


def confidence(support: int, contradict: int) -> float:
    """Starts unsure, firms up with repetition, and weakens when contradicted."""
    return (support + 1) / (support + contradict + 2)


FILE_TYPES = ('.csv', '.pdf', '.zip', '.xlsx', '.xls', '.docx', '.doc', '.pptx', '.txt', '.gz', '.tar', '.ics', '.apk', '.dmg', '.exe', '.msi')


def is_file_link(meta: dict[str, Any]) -> bool:
    """A link that downloads a file, like "Download the report": no page to open, but a control a person clicks and gets a file from."""
    attrs = meta.get('attributes') or {}
    return 'download' in attrs or urlsplit(str(attrs.get('href') or '')).path.lower().endswith(FILE_TYPES)


@dataclass
class Learned:
    new_edges: list[str] = field(default_factory=list)
    surprises: list[str] = field(default_factory=list)


class SiteMemory:
    """One file holds every site. Every read and write names the site, so sites can't mix."""

    def __init__(self, storage_dir: str | Path, website: str, read_only: bool = False):
        path = Path(storage_dir)
        path.mkdir(parents=True, exist_ok=True)
        self.path = path / 'site_memory.db'
        self.website = website
        self.db = sqlite3.connect(self.path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode = WAL;')
        self.db.executescript(SCHEMA)
        row = self.db.execute('SELECT MAX(run) AS run FROM runs WHERE website = ?', (website,)).fetchone()
        if read_only:  # for agents reading what's known, which isn't a new run
            self.run = row['run'] or 0
            return
        self.run = (row['run'] or 0) + 1
        self.db.execute('INSERT INTO runs (website, run, started) VALUES (?, ?, ?)', (website, self.run, _now()))
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # --- writing ---------------------------------------------------------------------------------

    def _node(self, node_id: str, node_type: str, name: str, **props: Any) -> None:
        row = self.db.execute('SELECT props FROM nodes WHERE website = ? AND id = ?', (self.website, node_id)).fetchone()
        if row is None:
            self.db.execute(
                'INSERT INTO nodes (id, website, type, name, props, first_run, last_run) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (node_id, self.website, node_type, name, json.dumps(props), self.run, self.run),
            )
            self.db.execute('UPDATE runs SET new_nodes = new_nodes + 1 WHERE website = ? AND run = ?', (self.website, self.run))
            return
        merged = {**json.loads(row['props']), **{k: v for k, v in props.items() if v is not None}}
        self.db.execute(
            'UPDATE nodes SET name = ?, props = ?, last_run = ?, times_seen = times_seen + 1 WHERE website = ? AND id = ?',
            (name, json.dumps(merged), self.run, self.website, node_id),
        )

    def _edge(self, src: str, relation: str, dst: str, held: bool = True, **props: Any) -> bool:
        """Returns whether this relationship is new."""
        row = self.db.execute(
            'SELECT props FROM edges WHERE website = ? AND src = ? AND relation = ? AND dst = ?', (self.website, src, relation, dst),
        ).fetchone()
        if row is None:
            self.db.execute(
                'INSERT INTO edges (website, src, relation, dst, support, contradict, first_run, last_run, props) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (self.website, src, relation, dst, int(held), int(not held), self.run, self.run, json.dumps(props)),
            )
            self.db.execute('UPDATE runs SET new_edges = new_edges + 1 WHERE website = ? AND run = ?', (self.website, self.run))
            return True
        merged = {**json.loads(row['props']), **props}
        self.db.execute(
            f"UPDATE edges SET {'support = support + 1' if held else 'contradict = contradict + 1'}, last_run = ?, props = ? WHERE website = ? AND src = ? AND relation = ? AND dst = ?",
            (self.run, json.dumps(merged), self.website, src, relation, dst),
        )
        return False

    def see_page(self, url: str, title: str, components: list[dict[str, Any]]) -> None:
        """A page was opened: what's on it, and what it links to, whether or not those were opened yet."""
        page = f'{PAGE}:{page_type_of(url)}'
        # A tab shows its URL as the title until the page loads, which is no name
        existing = self.node(page)
        self._node(page, PAGE, existing['name'] if existing else page_type_of(url), opened=True, url=url)
        for meta in components:
            component = component_id(meta)
            if component is None:
                continue
            attrs = meta.get('attributes') or {}
            self._node(component, COMPONENT, component_name(meta), tag=meta.get('tag_name'), role=meta.get('role'), type=attrs.get('type'),
                       in_form=bool(meta.get('in_form')) or None, **declared(meta))
            self._edge(page, CONTAINS, component)
            href = (meta.get('attributes') or {}).get('href')
            if isinstance(href, str) and href and not href.startswith(('#', 'javascript:', 'mailto:', 'tel:')) and not is_file_link(meta):
                destination = urljoin(url, href)
                if urlsplit(destination).netloc == urlsplit(url).netloc:
                    target = f'{PAGE}:{page_type_of(destination)}'
                    if not self.db.execute('SELECT 1 FROM nodes WHERE website = ? AND id = ?', (self.website, target)).fetchone():
                        self._node(target, PAGE, page_type_of(destination), opened=False, url=destination, label=component_name(meta))
                    self._edge(component, LINKS_TO, target)
        self.db.commit()

    def record_action(
        self,
        meta: dict[str, Any],
        before_url: str,
        after_url: str | None,
        before: list[dict[str, Any]],
        after: list[dict[str, Any]],
        succeeded: bool = True,
        action_type: str = 'click',
    ) -> Learned:
        """Learns what an action did by comparing the page before and after, and checks it against what was known."""
        learned = Learned()
        component = component_id(meta)
        if component is None:
            return learned
        self._node(component, COMPONENT, component_name(meta), tag=meta.get('tag_name'), role=meta.get('role'))
        known = {(r['relation'], r['dst']): r for r in self.edges_from(component)}
        self.db.execute('UPDATE runs SET actions = actions + 1 WHERE website = ? AND run = ?', (self.website, self.run))
        self.db.execute(
            "UPDATE nodes SET props = json_set(props, '$.tried', COALESCE(json_extract(props, '$.tried'), 0) + 1) WHERE website = ? AND id = ?",
            (self.website, component),
        )

        def relate(relation: str, target: str) -> None:
            if self._edge(component, relation, target):
                learned.new_edges.append(f'{component_name(meta)} {relation} {target}')

        if not succeeded:
            relate(FAILED, f'{PAGE}:{page_type_of(before_url)}')
            self._check(component, known, set(), learned)
            self._log(component, meta, before_url, action_type, 'the action failed')
            self.db.commit()
            return learned

        happened: set[tuple[str, str]] = set()
        before_page, after_page = page_type_of(before_url), page_type_of(after_url or before_url)
        if action_type in ('input', 'input_text', 'select_dropdown', 'select_option'):
            # Entering a value isn't expected to change the page, so it says nothing about being useless
            self._check(component, known, happened, learned)
            self._log(component, meta, before_url, action_type, 'value entered')
            self.db.commit()
            return learned
        if _without_fragment(after_url or before_url) != _without_fragment(before_url):
            target = f'{PAGE}:{after_page}'
            if not self.node(target):
                self._node(target, PAGE, after_page, opened=True, url=after_url)
            happened.add((LEADS_TO, target))
        else:
            before_ids = {c for c in map(component_id, before) if c}
            after_metas = {component_id(m): m for m in after if component_id(m)}
            appeared, gone = set(after_metas) - before_ids, before_ids - set(after_metas)
            before_metas = {component_id(m): m for m in before if component_id(m)}
            # What has no name, like a divider, an icon or a spinner, is decoration: it still counts for "the whole page changed" above,
            # but it is nothing a control reveals or hides. On a real site these were most of the graph, and most were contradicted
            decoration = lambda m: bool(m.get('unnamed')) and str(m.get('tag_name')).lower() not in ('input', 'select', 'textarea')  # a field with no label is still a field
            named_appeared = {t for t in appeared if not decoration(after_metas[t])}
            named_gone = {t for t in gone if not decoration(before_metas[t])}
            renamed = sum(1 for key in set(before_metas) & set(after_metas) if component_name(before_metas[key]) != component_name(after_metas[key]))
            # Most of a page changing at one URL is a global switch, like a language or theme. Not to be repeated.
            if (after_metas and len(appeared) > 0.5 * len(after_metas) and len(gone) > 0.5 * len(before_ids)) or renamed > 0.5 * max(1, len(after_metas)):
                self.db.execute(
                    "UPDATE nodes SET props = json_set(props, '$.blocked', 1, '$.changes_whole_page', 1) WHERE website = ? AND id = ?",
                    (self.website, component),
                )
                self._log(component, meta, before_url, action_type, 'changes the whole page')
                self.db.commit()
                return learned
            if len(appeared) <= MAX_CHANGES_PER_ACTION:
                for target in named_appeared:
                    self._node(target, COMPONENT, component_name(after_metas[target]), tag=after_metas[target].get('tag_name'), role=after_metas[target].get('role'))
                    happened.add((REVEALS, target))
            if len(gone) <= MAX_CHANGES_PER_ACTION:
                happened.update((HIDES, target) for target in named_gone if target != component)
            if not happened and str(after_url or before_url) == before_url:
                happened.add((NO_EFFECT, f'{PAGE}:{before_page}'))
            elif not happened:
                happened.add((LEADS_TO, f'{PAGE}:{after_page}'))
        for relation, target in happened:
            relate(relation, target)
        self._check(component, known, happened, learned)
        self._log(component, meta, before_url, action_type, self._describe_outcome(happened))
        self.db.commit()
        return learned

    def _describe_outcome(self, happened: set[tuple[str, str]]) -> str:
        for relation, target in happened:
            if relation == LEADS_TO:
                return f'goes to {target[len(PAGE) + 1:]}'
        revealed = [(self.node(t) or {}).get('name', '') for r, t in happened if r == REVEALS]
        if revealed:
            return 'reveals ' + ', '.join(sorted(n for n in revealed if n)[:3])
        if any(r == NO_EFFECT for r, _ in happened):
            return 'nothing visible'
        return 'the page changes'

    def _log(self, component: str, meta: dict[str, Any], url: str, action: str, outcome: str) -> None:
        seq = self.db.execute('SELECT COUNT(*) FROM actions WHERE website = ? AND run = ?', (self.website, self.run)).fetchone()[0]
        self.db.execute(
            'INSERT INTO actions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (self.website, self.run, seq, page_type_of(url), component, component_name(meta), action, outcome, '[]'),
        )

    def remember_understanding(self, purpose: str, main_flows: list[str]) -> None:
        """The current reading of what the site is for. It's replaced as more is learned."""
        self.db.execute('INSERT OR REPLACE INTO understanding VALUES (?, ?, ?, ?)', (self.website, purpose, json.dumps(main_flows), self.run))
        self.db.commit()

    def understanding(self) -> dict[str, Any]:
        row = self.db.execute('SELECT * FROM understanding WHERE website = ?', (self.website,)).fetchone()
        return {'purpose': row['purpose'], 'main_flows': json.loads(row['main_flows']), 'run': row['run']} if row else {}

    def _check(self, component: str, known: dict[tuple[str, str], Any], happened: set[tuple[str, str]], learned: Learned) -> None:
        """What was expected and didn't happen weakens that knowledge. If it was firm, that's a surprise worth a look."""
        for (relation, target), row in known.items():
            if relation not in (LEADS_TO, REVEALS, NO_EFFECT) or (relation, target) in happened or not happened:
                continue
            was_firm = confidence(row['support'], row['contradict']) >= FIRM
            self._edge(component, relation, target, held=False)
            if was_firm:
                actual = ', '.join(f'{r} {t}' for r, t in sorted(happened)) or 'nothing visible'
                learned.surprises.append(f'{component}: expected {relation} {target}, got {actual}')
                self.db.execute('INSERT INTO surprises VALUES (?, ?, ?, ?, ?, ?)', (self.website, self.run, component, f'{relation} {target}', actual, _now()))
                self.db.execute('UPDATE runs SET surprises = surprises + 1 WHERE website = ? AND run = ?', (self.website, self.run))

    def name_page(self, url: str, title: str) -> None:
        """The real title, read once a page has finished loading."""
        page = f'{PAGE}:{page_type_of(url)}'
        if title and self.node(page):
            self.db.execute('UPDATE nodes SET name = ? WHERE website = ? AND id = ?', (title[:120], self.website, page))
            self.db.commit()

    def see_messages(self, meta: dict[str, Any], lines: list[str]) -> None:
        """Text an action made appear: a success note, an error, a validation message."""
        component = component_id(meta)
        if component is None:
            return
        self._node(component, COMPONENT, component_name(meta), tag=meta.get('tag_name'), role=meta.get('role'))
        # The label of a control that appeared is a REVEALS, not something the site said
        labels = {row['name'].lower() for row in self.db.execute("SELECT name FROM nodes WHERE website = ? AND type = 'component'", (self.website,))}
        lines = [line for line in lines if ' '.join(line.split()).lower() not in labels]
        for line in lines:
            text = ' '.join(line.split())
            if 2 < len(text) <= 200:
                target = f'{MESSAGE}:{hashlib.sha256(text.lower().encode()).hexdigest()[:16]}'
                self._node(target, MESSAGE, text)
                self._edge(component, SHOWS, target)
        kept = [' '.join(line.split()) for line in lines if 2 < len(' '.join(line.split())) <= 200]
        if kept:
            self.db.execute(
                'UPDATE actions SET messages = ? WHERE rowid = (SELECT MAX(rowid) FROM actions WHERE website = ? AND run = ?)',
                (json.dumps(kept[:5]), self.website, self.run),
            )
        self.db.commit()

    def see_api_call(self, meta: dict[str, Any], method: str, url: str, status: int | None) -> None:
        component = component_id(meta)
        if component is None:
            return
        self._node(component, COMPONENT, component_name(meta), tag=meta.get('tag_name'), role=meta.get('role'))
        endpoint = page_type_of(url)
        target = f'{API}:{method} {endpoint}'
        self._node(target, API, f'{method} {endpoint}', method=method, endpoint=endpoint)
        self._edge(component, CALLS, target, status=status)
        self.db.commit()

    def mark_redirect(self, url: str, landed_url: str) -> None:
        """Opening this URL showed another page, like a module's address showing its first screen: it was opened, so it is no gap."""
        self._node(f'{PAGE}:{page_type_of(url)}', PAGE, page_type_of(url), opened=True, url=url, redirects_to=page_type_of(landed_url))
        self.db.commit()

    def mark_blocked(self, node_id: str) -> None:
        """Something the rules won't touch isn't a gap to fill. Reasons stay with the safety rules."""
        self.db.execute(
            "UPDATE nodes SET props = json_set(props, '$.blocked', 1) WHERE website = ? AND id = ?", (self.website, node_id),
        )
        self.db.commit()

    def finish_run(self) -> None:
        self.db.execute('UPDATE runs SET ended = ? WHERE website = ? AND run = ?', (_now(), self.website, self.run))
        self.db.commit()

    def remember_answer(self, key: str, answer: str) -> None:
        self.db.execute('INSERT OR REPLACE INTO answers VALUES (?, ?, ?)', (self.website, key, answer))
        self.db.commit()

    def recall_answer(self, key: str) -> str | None:
        row = self.db.execute('SELECT answer FROM answers WHERE website = ? AND key = ?', (self.website, key)).fetchone()
        return row['answer'] if row else None

    # --- reading ---------------------------------------------------------------------------------

    def edges_from(self, node_id: str, relation: str | None = None) -> list[sqlite3.Row]:
        sql = 'SELECT * FROM edges WHERE website = ? AND src = ?' + (' AND relation = ?' if relation else '')
        return self.db.execute(sql, (self.website, node_id, *([relation] if relation else []))).fetchall()

    def edges_to(self, node_id: str, relation: str | None = None) -> list[sqlite3.Row]:
        sql = 'SELECT * FROM edges WHERE website = ? AND dst = ?' + (' AND relation = ?' if relation else '')
        return self.db.execute(sql, (self.website, node_id, *([relation] if relation else []))).fetchall()

    def node(self, node_id: str) -> dict[str, Any] | None:
        row = self.db.execute('SELECT * FROM nodes WHERE website = ? AND id = ?', (self.website, node_id)).fetchone()
        return {**dict(row), 'props': json.loads(row['props'])} if row else None

    def known_effects(self, meta: dict[str, Any]) -> dict[str, Any]:
        """What this control has been seen to do, in a form decisions can use."""
        component = component_id(meta)
        node = self.node(component) if component else None
        if node is None:
            return {'known': False, 'tried': 0, 'effects': []}
        effects = []
        for row in self.edges_from(component):
            if row['relation'] in (CONTAINS, LINKS_TO):
                continue
            target = self.node(row['dst'])
            effects.append({
                'relation': row['relation'], 'target': target['name'] if target else row['dst'], 'target_id': row['dst'],
                'confidence': round(confidence(row['support'], row['contradict']), 2),
            })
        return {'known': True, 'tried': node['props'].get('tried', 0), 'effects': effects, 'blocked': bool(node['props'].get('blocked'))}

    def opens_unseen_page(self, meta: dict[str, Any]) -> bool:
        component = component_id(meta)
        for row in self.edges_from(component, LINKS_TO) if component else []:
            target = self.node(row['dst'])
            if target and not target['props'].get('opened'):
                return True
        return False

    def gaps(self) -> dict[str, list[dict[str, Any]]]:
        """What isn't known yet, for any agent deciding what to do next."""
        pages = self.db.execute('SELECT * FROM nodes WHERE website = ? AND type = ?', (self.website, PAGE)).fetchall()
        unopened, untested = [], []
        for page in pages:
            props = json.loads(page['props'])
            if props.get('blocked'):
                continue
            if not props.get('opened'):
                unopened.append({'page': page['name'], 'url': props.get('url'), 'label': props.get('label', '')})
                continue
            waiting = self.db.execute(
                """
                SELECT n.name FROM edges e JOIN nodes n ON n.website = e.website AND n.id = e.dst
                WHERE e.website = ? AND e.src = ? AND e.relation = ? AND COALESCE(json_extract(n.props, '$.tried'), 0) = 0
                AND COALESCE(json_extract(n.props, '$.blocked'), 0) = 0
                AND NOT EXISTS (SELECT 1 FROM edges l WHERE l.website = e.website AND l.src = e.dst AND l.relation = ?)
                """,
                (self.website, page['id'], CONTAINS, LINKS_TO),
            ).fetchall()
            if waiting:
                untested.append({'page': page['id'][len(PAGE) + 1:], 'url': props.get('url'), 'controls': [w['name'] for w in waiting]})
        untested.sort(key=lambda g: -len(g['controls']))
        uncertain = [
            {'relation': r['relation'], 'src': r['src'], 'dst': r['dst'], 'confidence': round(confidence(r['support'], r['contradict']), 2)}
            for r in self.db.execute(
                'SELECT * FROM edges WHERE website = ? AND relation IN (?, ?, ?) AND contradict > 0', (self.website, LEADS_TO, REVEALS, NO_EFFECT),
            )
        ]
        return {'unopened_pages': unopened, 'untested_pages': untested, 'uncertain': uncertain}

    def stats(self) -> dict[str, Any]:
        count = lambda sql: self.db.execute(sql, (self.website,)).fetchone()[0]
        return {
            'run': self.run,
            'pages': count("SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'page'"),
            'pages_opened': count("SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'page' AND json_extract(props, '$.opened') = 1"),
            'components': count("SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'component'"),
            'components_tried': count("SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'component' AND json_extract(props, '$.tried') > 0"),
            'messages': count("SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'message'"),
            'apis': count("SELECT COUNT(*) FROM nodes WHERE website = ? AND type = 'api'"),
            'learned_relationships': count("SELECT COUNT(*) FROM edges WHERE website = ? AND relation NOT IN ('CONTAINS', 'LINKS_TO', 'HAS_TEXT')"),
        }

    def run_history(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute('SELECT * FROM runs WHERE website = ? ORDER BY run', (self.website,))]

    def to_networkx(self) -> nx.MultiDiGraph:
        """For graph algorithms and other agents. Paths, hubs and communities come from here."""
        graph = nx.MultiDiGraph(website=self.website)
        for row in self.db.execute('SELECT * FROM nodes WHERE website = ?', (self.website,)):
            props = json.loads(row['props'])
            props['input_type'] = props.pop('type', None)
            graph.add_node(row['id'], type=row['type'], name=row['name'], **props)
        for row in self.db.execute('SELECT * FROM edges WHERE website = ?', (self.website,)):
            graph.add_edge(row['src'], row['dst'], key=row['relation'], relation=row['relation'], confidence=confidence(row['support'], row['contradict']),
                           support=row['support'], contradict=row['contradict'])
        return graph

    def path_to_page(self, from_url: str, page_type: str) -> list[str] | None:
        """The controls to use to reach a page, as learned from watching. None if no route is known yet."""
        graph = nx.DiGraph()
        for row in self.db.execute(
            'SELECT src, relation, dst, support, contradict FROM edges WHERE website = ? AND relation IN (?, ?, ?, ?)',
            (self.website, CONTAINS, LINKS_TO, LEADS_TO, REVEALS),
        ):
            if confidence(row['support'], row['contradict']) >= 0.5:
                graph.add_edge(row['src'], row['dst'])
        source, target = f'{PAGE}:{page_type_of(from_url)}', f'{PAGE}:{page_type}'
        try:
            route = nx.shortest_path(graph, source, target)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None
        return [(self.node(n) or {}).get('name', n) for n in route if n.startswith(COMPONENT)]

    def context_for(self, url: str, options: list[dict[str, Any]], limit: int = 900) -> str:
        """A short briefing for a decision: the site so far, and what's known about each option."""
        stats = self.stats()
        lines = [
            f"Run {stats['run']}. Known: {stats['pages_opened']} of {stats['pages']} pages opened, "
            f"{stats['components_tried']} of {stats['components']} controls tried.",
        ]
        unopened = self.gaps()['unopened_pages'][:4]
        if unopened:
            lines.append('Pages known but never opened: ' + ', '.join(u['page'] for u in unopened))
        return '\n'.join(lines)[:limit]

    def describe_option(self, meta: dict[str, Any]) -> str:
        """Known effect of one option, in a few words."""
        effects = self.known_effects(meta)
        if self.opens_unseen_page(meta):
            return 'opens a page not seen yet'
        if not effects['effects']:
            return 'never tried' if not effects['tried'] else 'tried, effect unclear'
        top = sorted(effects['effects'], key=lambda e: -e['confidence'])[:2]
        words = {
            LEADS_TO: 'leads to',
            REVEALS: 'reveals',
            HIDES: 'hides',
            NO_EFFECT: 'did nothing on',
            SHOWS: 'shows',
            CALLS: 'calls',
            FAILED: 'failed on',
        }
        return '; '.join(f"{words.get(e['relation'], e['relation'])} {e['target'][:40]}" for e in top)

    def report(self) -> str:
        """What is known and what isn't, for people."""
        stats = self.stats()
        gaps = self.gaps()
        from qa_agents.knowledge.flows import known_flows

        understood = self.understanding()
        lines = [
            '# Site knowledge',
            '',
            *(
                [f"**What this site is for, as understood in run {understood['run']}:** {understood['purpose']}", '']
                if understood.get('purpose')
                else []
            ),
            *(['## Main flows', *[f'- {flow}' for flow in understood.get('main_flows', [])], ''] if understood.get('main_flows') else []),
            '## Flows seen',
            *[f'- {flow[:200]}' for flow in known_flows(self, limit=30)],
            '',
            f"After {stats['run']} run(s): {stats['pages_opened']} of {stats['pages']} pages opened, {stats['components_tried']} of {stats['components']} controls tried, "
            f"{stats['learned_relationships']} relationships learned, {stats['messages']} messages and {stats['apis']} APIs seen.",
            '',
            '## Learning by run',
            '| Run | Actions | New things | New relationships | Surprises |',
            '| :--- | :--- | :--- | :--- | :--- |',
            *[f"| {r['run']} | {r['actions']} | {r['new_nodes']} | {r['new_edges']} | {r['surprises']} |" for r in self.run_history()],
            '',
            '## Learned relationships',
            '| Control | Does | To | Confidence |',
            '| :--- | :--- | :--- | :--- |',
        ]
        rows = self.db.execute(
            "SELECT * FROM edges WHERE website = ? AND relation NOT IN ('CONTAINS', 'LINKS_TO', 'HIDES', 'HAS_TEXT') ORDER BY support DESC LIMIT 60",
            (self.website,),
        ).fetchall()
        for row in rows:
            src, dst = self.node(row['src']) or {}, self.node(row['dst']) or {}
            cells = [
                src.get('name', row['src']),
                row['relation'],
                dst.get('name', row['dst'])[:70],
                f"{confidence(row['support'], row['contradict']):.2f}",
            ]
            lines.append('| ' + ' | '.join(str(c).replace('|', '/') for c in cells) + ' |')
        lines += ['', '## Gaps to fill next', f"- Pages never opened: {', '.join(g['page'] for g in gaps['unopened_pages'][:20]) or 'none'}"]
        lines += [f"- Controls never tried on {g['page']}: {', '.join(g['controls'][:8])}" for g in gaps['untested_pages'][:10]]
        lines += [f"- Unsure: {u['relation']} {u['src']} -> {u['dst']} ({u['confidence']})" for u in gaps['uncertain'][:10]]
        surprises = self.db.execute('SELECT * FROM surprises WHERE website = ? ORDER BY rowid DESC LIMIT 20', (self.website,)).fetchall()
        if surprises:
            lines += ['', '## Surprises', 'Firm knowledge that stopped holding: a change on the site, or possibly a bug.']
            lines += [f"- Run {s['run']}: {s['component']} expected {s['expected']}, got {s['actual']}" for s in surprises]
        return '\n'.join(lines) + '\n'


def _now() -> str:
    return datetime.now(UTC).isoformat()
