"""
Turns what an agent did into short flows a person or a model can read, such as
    /login: enter Email -> enter Password -> click Login => shows "Password is required"
and works out from the graph which flows could be tried next.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from browser_use.knowledge.memory_graph import COMPONENT, CONTAINS, LINKS_TO, PAGE, SiteMemory

FILLABLE_TYPES_EXCLUDED = ('file', 'checkbox', 'radio', 'submit', 'button', 'hidden', 'image', 'reset')
MAX_POSSIBLE_FLOWS = 60


@dataclass
class Flow:
    """A flow that could be tried: open a page, then use these controls in this order."""
    id: str
    page: str
    url: str
    controls: list[str] = field(default_factory=list)
    text: str = ''
    kind: str = 'try_control'

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def known_flows(memory: SiteMemory, limit: int = 40) -> list[str]:
    """What has been done and what came back, most frequent first, without repeats."""
    rows = memory.db.execute(
        'SELECT * FROM actions WHERE website = ? ORDER BY run, seq', (memory.website,),
    ).fetchall()
    counts: dict[str, int] = {}
    page, steps, previous_run = None, [], None

    def close(result: str) -> None:
        nonlocal steps
        if page and steps:
            text = f"{page}: {' -> '.join(steps)} => {result}"
            counts[text] = counts.get(text, 0) + 1
        steps = []

    for row in rows:
        if row['page'] != page or row['run'] != previous_run:
            close('left unfinished')
            page, previous_run = row['page'], row['run']
        verb = 'enter' if row['action'] in ('input', 'input_text') else 'choose' if row['action'].startswith('select') else 'click'
        step = f"{verb} {row['name']}"
        if not steps or steps[-1] != step:
            steps.append(step)
        if verb == 'click':
            close(_result(row))
    close('left unfinished')
    ordered = sorted(counts, key=lambda text: -counts[text])[:limit]
    return [f'{text} (seen {counts[text]}x)' if counts[text] > 1 else text for text in ordered]


def _result(row: Any) -> str:
    messages = json.loads(row['messages'] or '[]')
    outcome = row['outcome'] or 'nothing visible'
    return f'{outcome}, shows ' + '; '.join(f'"{m[:70]}"' for m in messages[:2]) if messages else outcome


def possible_flows(memory: SiteMemory) -> list[Flow]:
    """What the graph says could still be learned. Things the rules refuse are never offered."""
    flows: list[Flow] = []

    def add(page: str, url: str, controls: list[str], text: str, kind: str) -> None:
        flows.append(Flow(id=f'P{len(flows) + 1}', page=page, url=url, controls=controls, text=text, kind=kind))

    gaps = memory.gaps()
    for gap in gaps['unopened_pages']:
        add(gap['page'], gap['url'], [], f"Open {gap['page']}", 'open_page')

    pages = memory.db.execute('SELECT * FROM nodes WHERE website = ? AND type = ?', (memory.website, PAGE)).fetchall()
    for page in pages:
        props = json.loads(page['props'])
        if not props.get('opened') or props.get('blocked') or not props.get('url'):
            continue
        route = page['id'][len(PAGE) + 1:]
        fields, submits, others = [], [], []
        for edge in memory.edges_from(page['id'], CONTAINS):
            node = memory.node(edge['dst'])
            if not node or node['props'].get('blocked'):
                continue
            tag = str(node['props'].get('tag') or '').lower()
            kind = str(node['props'].get('type') or '').lower()
            if tag in ('input', 'textarea') and kind not in FILLABLE_TYPES_EXCLUDED:
                fields.append(node)
            elif tag == 'button' and node['props'].get('in_form'):
                submits.append(node)
            elif not node['props'].get('tried') and not memory.edges_from(edge['dst'], LINKS_TO):
                others.append(node)
        tried_together = {row['flow'] for row in memory.db.execute('SELECT DISTINCT flow FROM missions_done WHERE website = ?', (memory.website,))}
        for submit in submits[:2]:
            if fields:
                full = [f['id'] for f in fields] + [submit['id']]
                names = ' -> '.join(f"enter {f['name']}" for f in fields)
                if _key(full) not in tried_together:
                    add(route, props['url'], full, f"{route}: {names} -> click {submit['name']}, to see what a complete submit does", 'complete_form')
                if _key([submit['id']]) not in tried_together:
                    add(route, props['url'], [submit['id']], f"{route}: click {submit['name']} with nothing filled, to see how it validates", 'empty_form')
        for node in others:
            add(route, props['url'], [node['id']], f"{route}: try {node['name']}, whose effect is unknown", 'try_control')
    return flows[:MAX_POSSIBLE_FLOWS]


def _key(controls: list[str]) -> str:
    return '|'.join(controls)


def mark_flow_done(memory: SiteMemory, controls: list[str]) -> None:
    memory.db.execute('INSERT OR IGNORE INTO missions_done VALUES (?, ?, ?)', (memory.website, _key(controls), memory.run))
    memory.db.commit()


def default_order(flows: list[Flow]) -> list[Flow]:
    """Without a model: forms and new pages teach the most about what a site does."""
    rank = {'complete_form': 0, 'open_page': 1, 'empty_form': 2, 'try_control': 3}
    return sorted(flows, key=lambda f: rank.get(f.kind, 9))


def planning_prompt(memory: SiteMemory, known: list[str], possible: list[Flow]) -> str:
    """Everything the model needs to choose, kept short because it's a small model."""
    return (
        'You are learning how a website works, by exploring it over repeated runs.\n'
        f"Pages seen: {', '.join(_page_names(memory))[:500]}\n\n"
        'Flows already seen (actions => what happened):\n' + ('\n'.join(f'- {line[:170]}' for line in known[:20]) or '- none yet') + '\n\n'
        'Flows that could be tried next:\n' + '\n'.join(f'{flow.id}: {flow.text[:150]}' for flow in default_order(possible)[:25]) + '\n\n'
        "Decide what this site is for, then order the flows by how much each would teach about the site's main functionality. "
        'Prefer the core purpose of the site over legal pages, and unknown behaviour over what is already seen.\n'
        'Reply with the purpose, the main flows of the site as you understand them so far, and the ids of the best flows, best first.'
    )


def _page_names(memory: SiteMemory) -> list[str]:
    return [row['id'][len(PAGE) + 1:] for row in memory.db.execute(
        "SELECT id FROM nodes WHERE website = ? AND type = ? AND json_extract(props, '$.opened') = 1", (memory.website, PAGE),
    )]


__all__ = ['COMPONENT', 'Flow', 'default_order', 'known_flows', 'mark_flow_done', 'planning_prompt', 'possible_flows']
