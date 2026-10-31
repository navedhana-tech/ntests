"""
Builds a site model from exploration data, so a site can be understood from several perspectives:
    - page types: near-duplicate states and URLs grouped into the features they represent
    - a property graph: how pages, controls, forms, fields and APIs relate, with graph analysis
    - a relational database: pages, values, statements and APIs, for exact questions
    - a search index: keywords (BM25) and meaning (vectors) combined with reciprocal rank fusion
The model is derived data. knowledge.db and the snapshots stay the source of truth, so it can be
rebuilt at any time.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import networkx as nx
import numpy as np

from browser_use.exploration.planner import CONSEQUENTIAL_LABEL, SESSION_ENDING_LABEL

_ID_SEGMENT = re.compile(r'^(\d+|[0-9a-f]{8,}|[0-9a-f-]{32,36}|(?=.*\d)[0-9a-z]{16,}|.*[-_]\d+)$', re.IGNORECASE)
_MONEY = re.compile(r'(?:[$₹£€]|\bRs\.?\s?)\s?\d[\d,]*(?:\.\d+)?')
_COUNT = re.compile(r'\b(\d+)\s+(products?|items?|results?|orders?|books?)\b', re.IGNORECASE)
_STATEMENT = re.compile(r'\b(free|at least|minimum|maximum|must|required|only|up to|no more than)\b|\bover\s+[$₹£€]', re.IGNORECASE)
_SUCCESS = re.compile(r'\b(thanks|thank you|success|sent|saved)\b', re.IGNORECASE)
RRF_K = 60  # the usual constant in reciprocal rank fusion
SLOW_MS = 2000


def template_of(route: str) -> str:
    """/product/12 and /product/99 are one feature: /product/{id}."""
    parts = [('{id}' if _ID_SEGMENT.match(p) else p) for p in route.split('/') if p]
    return '/' + '/'.join(parts)


def _page_name(snapshots: list[Any], template: str) -> str:
    """Tabs show their URL as the title until the page loads, which is no name."""
    for snapshot in snapshots:
        if snapshot.title and not re.match(r'^(https?://)?[\w.-]+(:\d+)?(/\S*)?$', snapshot.title):
            return snapshot.title
    return template


def classify_page(template: str, title: str, text: str, controls: list[str], fields: list[dict[str, Any]], money: int) -> str:
    """A rule-based first reading of what a page is for. Evidence, not a claim about intent."""
    names = ' '.join(controls).lower()
    where = f'{template} {title}'.lower()
    if any(f.get('type') == 'password' for f in fields):
        # Controls don't decide this: login pages commonly link to registration
        return 'register' if re.search(r'regist|sign ?up|create', where) else 'login'
    if 'checkout' in where or re.search(r'\bpay\b', names):
        return 'checkout'
    adds_to_cart = re.search(r'add to (cart|basket|bag)', names)
    if re.search(r'cart|basket', where) and not adds_to_cart:
        return 'cart'
    if adds_to_cart or (money == 1 and '{id}' in template):
        return 'product'
    if 'search' in where:
        return 'search'
    # Search, sort and filter boxes on a page of products don't make it a form
    if money > 1 and not any(f.get('required') for f in fields):
        return 'listing'
    if fields:
        return 'form'
    if re.search(r'account|profile|orders|dashboard', where):
        return 'account'
    return 'content'


class SiteModel:
    """Read access to a built model: exact questions by SQL, relationships by graph, wording by search."""

    def __init__(self, folder: str | Path, store: Any = None, website_id: str | None = None):
        self.folder = Path(folder)
        self.db = sqlite3.connect(self.folder / 'site_model.db')
        self.db.row_factory = sqlite3.Row
        self.graph = nx.node_link_graph(json.loads((self.folder / 'site_graph.json').read_text(encoding='utf-8')), edges='edges')
        self.store = store
        self.website_id = website_id

    def close(self) -> None:
        self.db.close()

    def query(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(sql, params)]

    def _keyword_search(self, text: str, limit: int) -> list[str]:
        words = re.findall(r'\w+', text)
        if not words:
            return []
        # Every word first, for precision. Long natural language rarely matches that, so any word next.
        for joiner in (' ', ' OR '):
            match = joiner.join(f'"{w}"' for w in words)
            rows = self.db.execute('SELECT url FROM page_search WHERE page_search MATCH ? ORDER BY bm25(page_search) LIMIT ?', (match, limit)).fetchall()
            if rows:
                return [r['url'] for r in rows]
        return []

    def _meaning_search(self, text: str, limit: int) -> list[str]:
        if self.store is None or not self.website_id:
            return []
        hits = self.store.vector_index.query_states(text, website_id=self.website_id, top_k=limit, similarity_threshold=0.25)
        urls = {r['state_id']: r['url'] for r in self.query('SELECT state_id, url FROM pages')}
        return [urls[state_id] for state_id, _ in hits if state_id in urls]

    def search(self, text: str, limit: int = 5) -> list[str]:
        """Pages for a question, merging keyword and meaning ranks so neither needs a shared score scale."""
        scores: dict[str, float] = defaultdict(float)
        for ranking in (self._keyword_search(text, 20), self._meaning_search(text, 20)):
            for rank, url in enumerate(dict.fromkeys(ranking), 1):
                scores[url] += 1 / (RRF_K + rank)
        return sorted(scores, key=scores.get, reverse=True)[:limit]

    def neighbours(self, template: str) -> dict[str, list[str]]:
        node = f'page:{template}'
        return {
            'from': sorted(n for n in self.graph.predecessors(node) if n.startswith('page:')),
            'to': sorted(n for n in self.graph.successors(node) if n.startswith('page:')),
        }


def _page_values(url: str, template: str, title: str, text: str) -> tuple[list[tuple], list[str]]:
    values, statements = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for money in _MONEY.findall(line):
            context = line.replace(money, '').strip(' :-') or title
            values.append((url, template, 'money', money, context[:120]))
        for number, noun in _COUNT.findall(line):
            values.append((url, template, 'count', number, noun.lower()))
        if _STATEMENT.search(line) and len(line) < 200:
            statements.append(line)
    return values, statements


def _analyse_graph(pages: nx.DiGraph) -> dict[str, Any]:
    if not pages.number_of_nodes():
        return {'rank': {}, 'dead_ends': [], 'one_way': [], 'bottlenecks': [], 'areas': {}}
    rank = nx.pagerank(pages) if pages.number_of_edges() else {n: 0.0 for n in pages}
    undirected = pages.to_undirected()
    communities = nx.community.louvain_communities(undirected, seed=1) if undirected.number_of_edges() else [{n} for n in pages]
    areas = {node: index for index, members in enumerate(communities) for node in members}
    return {
        'rank': rank,
        'dead_ends': sorted(n for n in pages if pages.in_degree(n) and not pages.out_degree(n)),
        'one_way': sorted(f'{a} -> {b}' for a, b in pages.edges if a != b and not nx.has_path(pages, b, a)),
        'bottlenecks': sorted(nx.articulation_points(undirected)),
        'areas': areas,
    }


def _similar_pages(rows: list[sqlite3.Row], type_of_state: dict[str, str]) -> tuple[list[tuple[str, str, float]], list[tuple[str, str]]]:
    """Page types whose meaning is close, and states unlike the rest of their page type."""
    by_type: dict[str, list[np.ndarray]] = defaultdict(list)
    state_vectors: dict[str, list[tuple[str, np.ndarray]]] = defaultdict(list)
    for row in rows:
        template = type_of_state.get(row['state_id'])
        if template:
            vector = np.asarray(json.loads(row['embedding_json']), dtype=float)
            by_type[template].append(vector)
            state_vectors[template].append((row['state_id'], vector))

    unit = lambda v: v / (np.linalg.norm(v) or 1.0)
    centres = {t: unit(np.mean(vs, axis=0)) for t, vs in by_type.items()}
    names = sorted(centres)
    similar = [
        (a, b, round(float(centres[a] @ centres[b]), 3))
        for i, a in enumerate(names) for b in names[i + 1:]
        if centres[a] @ centres[b] >= 0.75
    ]
    outliers = []
    for template, members in state_vectors.items():
        if len(members) < 5:
            continue
        distances = np.array([float(centres[template] @ unit(v)) for _, v in members])
        for (state_id, _), distance in zip(members, distances):
            if distance < distances.mean() - 2 * distances.std():
                outliers.append((template, state_id))
    return similar, outliers


SCHEMA = """
CREATE TABLE page_types (template TEXT PRIMARY KEY, kind TEXT, name TEXT, pages INTEGER, states INTEGER, avg_load_ms REAL,
    requires_login INTEGER, area INTEGER, importance REAL);
CREATE TABLE pages (url TEXT, template TEXT, state_id TEXT PRIMARY KEY, title TEXT, load_ms INTEGER, screenshot TEXT, text TEXT);
CREATE TABLE controls (template TEXT, name TEXT, role TEXT, tag TEXT, tried INTEGER, site_wide INTEGER, PRIMARY KEY (template, name, tag));
CREATE TABLE forms (id INTEGER PRIMARY KEY, template TEXT, form_name TEXT, method TEXT, action TEXT, submitted INTEGER);
CREATE TABLE fields (form_id INTEGER, name TEXT, label TEXT, type TEXT, required INTEGER);
CREATE TABLE api_calls (template TEXT, method TEXT, endpoint TEXT, status INTEGER, ms INTEGER, fields TEXT, response TEXT);
CREATE TABLE page_values (url TEXT, template TEXT, kind TEXT, value TEXT, context TEXT);
CREATE TABLE statements (template TEXT, text TEXT, PRIMARY KEY (template, text));
CREATE TABLE errors (template TEXT, text TEXT, PRIMARY KEY (template, text));
CREATE TABLE leads (kind TEXT, target TEXT, detail TEXT);
CREATE VIRTUAL TABLE page_search USING fts5(url UNINDEXED, title, controls, text);
"""


def build_site_model(store: Any, domain: str, folder: str | Path) -> SiteModel:
    """Builds every layer from stored exploration data and writes them to the folder."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    dataset = store.export_observation_dataset(domain)
    db_file = folder / 'site_model.db'
    db_file.unlink(missing_ok=True)
    db = sqlite3.connect(db_file)
    db.executescript(SCHEMA)

    type_of_state = {s.id: template_of(s.url_route) for s in dataset.page_states}
    states_by_type: dict[str, list[Any]] = defaultdict(list)
    for state in dataset.page_states:
        states_by_type[type_of_state[state.id]].append(state)

    elements_by_state: dict[str, list[Any]] = defaultdict(list)
    for element in dataset.elements:
        elements_by_state[element.state_id].append(element)
    tried = {t.logical_element_id for t in dataset.transitions if t.logical_element_id}
    tried |= {t.target_element_id for t in dataset.transitions if t.target_element_id}
    submitted_routes = {type_of_state.get(t.source_state_id) for t in dataset.transitions if t.action_type in ('input', 'fill', 'type')}

    # A control on most page types is navigation, which says nothing about any one page
    types_with: dict[str, set[str]] = defaultdict(set)
    for state_id, elements in elements_by_state.items():
        for element in elements:
            if element.ax_name:
                types_with[element.ax_name.strip()].add(type_of_state.get(state_id, ''))
    site_wide_at = max(3, len(states_by_type) // 2)

    graph = nx.MultiDiGraph(site=dataset.website.origin)
    pages_graph = nx.DiGraph()
    leads: list[tuple[str, str, str]] = []
    kinds: dict[str, str] = {}
    unnamed_on: list[str] = []
    money_by_type: dict[str, int] = {}

    for template, states in sorted(states_by_type.items()):
        snapshots = [dataset.snapshots[s.id] for s in states if s.id in dataset.snapshots]
        loads = [s.load_ms for s in snapshots if s.load_ms is not None]
        urls = sorted({urlsplit(s.url_full).path + (f'?{urlsplit(s.url_full).query}' if urlsplit(s.url_full).query else '') for s in states})
        controls: dict[tuple[str, str], tuple[str | None, bool, bool]] = {}
        unnamed = Counter()
        for state in states:
            for element in elements_by_state.get(state.id, []):
                name = (element.ax_name or '').strip()
                if not name:
                    if element.tag_name in ('a', 'button'):
                        unnamed[element.tag_name] += 1
                    continue
                site_wide = len(types_with[name]) >= site_wide_at
                was_tried = element.id in tried or element.logical_element_id in tried
                previous = controls.get((name, element.tag_name))
                controls[(name, element.tag_name)] = (element.role, site_wide, was_tried or bool(previous and previous[2]))

        forms: dict[tuple, dict[str, Any]] = {}
        for snapshot in snapshots:
            for form in snapshot.form_structures:
                forms[(form.get('id'), form.get('name'), form.get('action'))] = form
        fields = [f for form in forms.values() for f in form.get('fields') or []]
        full_text = '\n'.join(dict.fromkeys(s.page_text for s in snapshots if s.page_text))
        own_controls = [name for (name, _), info in controls.items() if not info[1]]
        money_per_page = max((len(_MONEY.findall(s.page_text)) for s in snapshots), default=0)
        name = _page_name(snapshots, template)
        kind = classify_page(template, name, full_text, own_controls, fields, money_per_page)
        kinds[template] = kind
        money_by_type[template] = money_per_page

        graph.add_node(f'page:{template}', type='page', kind=kind, name=name)
        pages_graph.add_node(template)
        db.execute(
            'INSERT INTO page_types (template, kind, name, pages, states, avg_load_ms) VALUES (?, ?, ?, ?, ?, ?)',
            (template, kind, name, len(urls), len(states), sum(loads) / len(loads) if loads else None),
        )

        for state in states:
            snapshot = dataset.snapshots.get(state.id)
            text = snapshot.page_text if snapshot else ''
            db.execute(
                'INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?, ?)',
                (state.url_full, template, state.id, state.title, snapshot.load_ms if snapshot else None, snapshot.screenshot_path if snapshot else None, text),
            )
            db.execute('INSERT INTO page_search VALUES (?, ?, ?, ?)', (
                state.url_full, state.title, ' '.join(own_controls), text,
            ))
            values, statements = _page_values(state.url_full, template, state.title, text)
            db.executemany('INSERT INTO page_values VALUES (?, ?, ?, ?, ?)', values)
            db.executemany('INSERT OR IGNORE INTO statements VALUES (?, ?)', [(template, s) for s in statements])

        for (name, tag), (role, site_wide, was_tried) in controls.items():
            db.execute('INSERT INTO controls VALUES (?, ?, ?, ?, ?, ?)', (template, name, role, tag, int(was_tried), int(site_wide)))
            if not site_wide:
                node = f'control:{template}:{name}'
                graph.add_node(node, type='control', name=name, role=role, tried=was_tried)
                graph.add_edge(f'page:{template}', node, relation='HAS_CONTROL')
        if unnamed:
            unnamed_on.append(template)

        for key, form in forms.items():
            cursor = db.execute(
                'INSERT INTO forms (template, form_name, method, action, submitted) VALUES (?, ?, ?, ?, ?)',
                (template, form.get('id') or form.get('name'), form.get('method'), form.get('action'), int(template in submitted_routes)),
            )
            form_node = f'form:{template}:{form.get("id") or form.get("name") or cursor.lastrowid}'
            graph.add_node(form_node, type='form', method=form.get('method'), action=form.get('action'))
            graph.add_edge(f'page:{template}', form_node, relation='HAS_FORM')
            for field in form.get('fields') or []:
                name = field.get('label') or field.get('name') or field.get('id') or field.get('tag') or ''
                db.execute('INSERT INTO fields VALUES (?, ?, ?, ?, ?)', (cursor.lastrowid, name, field.get('label'), field.get('type') or field.get('tag'), int(bool(field.get('required')))))
                field_node = f'{form_node}:{name}'
                graph.add_node(field_node, type='field', name=name, field_type=field.get('type') or field.get('tag'), required=bool(field.get('required')))
                graph.add_edge(form_node, field_node, relation='HAS_FIELD')

        for snapshot in snapshots:
            for call in snapshot.network_log:
                endpoint = template_of(urlsplit(str(call.get('url', ''))).path)
                db.execute('INSERT INTO api_calls VALUES (?, ?, ?, ?, ?, ?, ?)', (
                    template, call.get('method'), endpoint, call.get('status'), call.get('ms'), json.dumps(call.get('fields') or []), call.get('response'),
                ))
                node = f"api:{call.get('method')} {endpoint}"
                graph.add_node(node, type='api', method=call.get('method'), endpoint=endpoint)
                graph.add_edge(f'page:{template}', node, relation='CALLS', status=call.get('status'))
                if call.get('method') != 'GET' and (call.get('status') or 0) >= 400 and call.get('status') not in (401, 403) and _SUCCESS.search(snapshot.page_text):
                    leads.append(('success_after_api_failure', template, f"{call.get('method')} {endpoint} returned {call.get('status')} while the page text shows success wording"))
            for error in snapshot.browser_errors:
                db.execute('INSERT OR IGNORE INTO errors VALUES (?, ?)', (template, error))

        if loads and max(loads) > SLOW_MS:
            leads.append(('slow_page', template, f'Took {max(loads)} ms to load, over the {SLOW_MS} ms guide'))

    # A detail page can show a few related prices. Far fewer than a real listing means it isn't one.
    most_prices = max(money_by_type.values(), default=0)
    for template, kind in kinds.items():
        if kind == 'listing' and '{id}' in template and money_by_type[template] * 2 <= most_prices:
            kinds[template] = 'product'
            db.execute('UPDATE page_types SET kind = ? WHERE template = ?', ('product', template))
            graph.nodes[f'page:{template}']['kind'] = 'product'

    # Relationships between pages, and which pages protected links led to login from
    protected: set[str] = set()
    origin = urlsplit(dataset.website.origin).netloc
    links: dict[str, set[str]] = defaultdict(set)
    for state_id, elements in elements_by_state.items():
        source = type_of_state.get(state_id)
        for element in elements:
            parts = urlsplit(str(element.attributes.get('href') or ''))
            if source and parts.path.startswith('/') and parts.netloc in ('', origin):
                links[source].add(template_of(parts.path))
    never_opened: set[str] = set()
    for source, targets in links.items():
        for target in targets:
            if target in states_by_type:
                pages_graph.add_edge(source, target)
                graph.add_edge(f'page:{source}', f'page:{target}', relation='LINKS_TO')
            elif not SESSION_ENDING_LABEL.search(target) and not CONSEQUENTIAL_LABEL.search(target):
                never_opened.add(target)

    for tr in dataset.transitions:
        source = type_of_state.get(tr.source_state_id)
        target = type_of_state.get(tr.target_state_id or '')
        if not source or not target:
            continue
        if tr.action_type != 'navigate':
            pages_graph.add_edge(source, target)
        graph.add_edge(f'page:{source}', f'page:{target}', relation='VISITED_BY', action=tr.action_type, status=str(tr.validation_status.value))
        expected = re.search(r"Navigation to '?(\S+?)'?$", tr.expected_outcome or '')
        if expected and kinds.get(target) == 'login':
            wanted = template_of(urlsplit(expected.group(1)).path)
            if wanted != target:
                protected.add(wanted)
                graph.add_edge(f'page:{wanted}', f'page:{target}', relation='REQUIRES_LOGIN_AT')

    analysis = _analyse_graph(pages_graph)
    for template in states_by_type:
        db.execute('UPDATE page_types SET requires_login = ?, area = ?, importance = ? WHERE template = ?', (
            int(template in protected), analysis['areas'].get(template), round(analysis['rank'].get(template, 0.0), 4), template,
        ))
    for template in analysis['dead_ends']:
        leads.append(('dead_end', template, 'Entered but no recorded way out'))

    # Members of a page type should look alike, so the one that differs deserves a look
    for template, states in states_by_type.items():
        priced = [(s, len(_MONEY.findall(dataset.snapshots[s.id].page_text))) for s in states if s.id in dataset.snapshots and dataset.snapshots[s.id].page_text]
        with_price = [s for s, count in priced if count]
        if len(priced) >= 3 and len(with_price) >= 2 * len(priced) / 3:
            for state, count in priced:
                if not count:
                    leads.append(('missing_value', template, f'{state.url_full} shows no price, unlike the other {len(with_price)} pages of its type'))

    # A product named in a listing should cost the same on its own page
    listed: dict[str, set[str]] = defaultdict(set)
    for value, context, template in db.execute("SELECT value, context, template FROM page_values WHERE kind = 'money'").fetchall():
        if kinds.get(template) == 'listing' and 3 < len(context) < 80:
            listed[context].add(value)
    for state in dataset.page_states:
        snapshot = dataset.snapshots.get(state.id)
        if not snapshot or kinds.get(type_of_state[state.id]) != 'product':
            continue
        shown = set(_MONEY.findall(snapshot.page_text))
        for product, prices in listed.items():
            if product in snapshot.page_text and shown and not shown & prices:
                leads.append(('inconsistent_value', product, f"Listed at {', '.join(sorted(prices))} but {state.url_full} shows {', '.join(sorted(shown))}"))

    with store.db_manager.connection() as conn:
        rows = conn.execute('SELECT state_id, embedding_json FROM state_embeddings WHERE website_id = ?;', (dataset.website.id,)).fetchall()
    similar, outliers = _similar_pages(rows, type_of_state)
    for a, b, score in similar:
        graph.add_edge(f'page:{a}', f'page:{b}', relation='SIMILAR_TO', score=score)
    for template, state_id in outliers:
        leads.append(('unusual_page', template, f'State {state_id} reads unlike the rest of its page type'))

    if unnamed_on:
        leads.append(('no_accessible_name', ', '.join(sorted(unnamed_on)[:5]), f'Links or buttons without an accessible name on {len(unnamed_on)} page type(s)'))
    for target in sorted(never_opened):
        leads.append(('never_opened', target, 'The site links here, but exploration never opened it'))
    db.executemany('INSERT INTO leads VALUES (?, ?, ?)', list(dict.fromkeys(leads)))
    db.commit()
    db.close()

    (folder / 'site_graph.json').write_text(json.dumps(nx.node_link_data(graph, edges='edges'), indent=1, default=str), encoding='utf-8')
    nx.write_graphml(_graphml_safe(graph), folder / 'site_graph.graphml')
    (folder / 'graph_analysis.json').write_text(json.dumps({
        'dead_ends': analysis['dead_ends'], 'one_way': analysis['one_way'], 'bottlenecks': analysis['bottlenecks'],
        'similar_page_types': similar,
    }, indent=1), encoding='utf-8')
    return SiteModel(folder, store=store, website_id=dataset.website.id)


def _graphml_safe(graph: nx.MultiDiGraph) -> nx.MultiDiGraph:
    """GraphML, which Gephi and yEd open, has no null values."""
    clean = nx.MultiDiGraph()
    for node, data in graph.nodes(data=True):
        clean.add_node(node, **{k: v for k, v in data.items() if v is not None})
    for a, b, data in graph.edges(data=True):
        clean.add_edge(a, b, **{k: v for k, v in data.items() if v is not None})
    return clean


def render_understanding(model: SiteModel) -> str:
    """What the agents understood, in a form a person can check."""
    types = model.query('SELECT * FROM page_types ORDER BY importance DESC')
    lines = [f"# Site understanding: {model.graph.graph.get('site', '')}", '', '## Pages by importance',
             '| Page type | Purpose | Name | Pages | Login needed | Importance |', '| :--- | :--- | :--- | :--- | :--- | :--- |']
    lines += [
        f"| `{t['template']}` | {t['kind']} | {t['name'].replace('|', '/')} | {t['pages']} | {'yes' if t['requires_login'] else ''} | {t['importance']} |"
        for t in types
    ]
    lines += ['', '## How pages connect', '```mermaid', 'flowchart LR']
    ids = {t['template']: f'p{i}' for i, t in enumerate(types)}
    lines += [f"  {ids[t['template']]}[\"{t['template']} ({t['kind']})\"]" for t in types]
    seen = set()
    for a, b, data in model.graph.edges(data=True):
        if data.get('relation') == 'LINKS_TO' and a != b:
            pair = (a[5:], b[5:])
            if pair not in seen and pair[0] in ids and pair[1] in ids:
                seen.add(pair)
                lines.append(f'  {ids[pair[0]]} --> {ids[pair[1]]}')
    lines += ['```', '']

    analysis = json.loads((model.folder / 'graph_analysis.json').read_text(encoding='utf-8'))
    lines += ['## Structure', f"- Dead ends: {', '.join(analysis['dead_ends']) or 'none'}", f"- Bottlenecks (losing one cuts the map apart): {', '.join(analysis['bottlenecks']) or 'none'}", f"- One-way links: {len(analysis['one_way'])}", '']

    forms = model.query('SELECT f.id, f.template, f.form_name, f.method, f.submitted FROM forms f')
    lines += ['## Forms', *([] if forms else ['None seen.'])]
    for form in forms:
        fields = model.query('SELECT name, type, required FROM fields WHERE form_id = ?', form['id'])
        if not fields:
            continue
        described = ', '.join(f"{x['name']} ({x['type']}{', required' if x['required'] else ''})" for x in fields)
        lines.append(f"- `{form['template']}` {form['form_name'] or ''}: {described or 'no fields'}")

    apis = model.query('SELECT method, endpoint, GROUP_CONCAT(DISTINCT status) AS statuses, GROUP_CONCAT(DISTINCT template) AS used_by FROM api_calls GROUP BY method, endpoint')
    lines += ['', '## APIs seen', *([] if apis else ['None seen.'])]
    lines += [f"- {a['method']} `{a['endpoint']}`: status {a['statuses']}, from {a['used_by']}" for a in apis]

    statements = model.query('SELECT DISTINCT text FROM statements LIMIT 20')
    lines += ['', "## The site's own statements", 'Possible rules to test.', *([f"- {s['text']}" for s in statements] or ['None seen.'])]

    tried = model.query('SELECT SUM(tried) AS tried, COUNT(*) AS total FROM controls WHERE site_wide = 0')[0]
    lines += ['', '## Coverage', f"- Page-specific controls tried: {tried['tried'] or 0} of {tried['total']}"]

    leads = model.query('SELECT * FROM leads ORDER BY kind')
    lines += ['', '## Leads to test', 'Suspicions from analysis. None is a confirmed bug.', *([] if leads else ['None.'])]
    lines += [f"- **{lead['kind']}** `{lead['target']}`: {lead['detail']}" for lead in leads]
    return '\n'.join(lines) + '\n'
