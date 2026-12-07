"""
Components bigger than one control, found from the page's own structure and ARIA roles, so on any site and in any language:
a set of tabs, a table, pagination (a few numbered links together), a group of filter checkboxes, an open dialog, a search
box. Each is kept per page, and gets the experiments a QA engineer would run on it: open each tab, go to the next page of a
list, turn a filter on, choose another option in a dropdown that belongs to no form. What happened is recorded like any flow.
"""

from __future__ import annotations

import json
from typing import Any

from qa_agents.knowledge.memory_graph import component_id, component_name, page_type_of
from qa_agents.learning_agent.browser_actions_kinds import is_plain_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS page_widgets (
    website TEXT, page TEXT, kind TEXT, name TEXT, members TEXT DEFAULT '[]', details TEXT DEFAULT '{}', seen INTEGER DEFAULT 0,
    first_run INTEGER, last_run INTEGER, PRIMARY KEY (website, page, kind, name)
);
"""
TABS, TABLE, PAGINATION, FILTERS, DIALOG, SEARCH, LIST, SORTABLE = 'tabs', 'table', 'pagination', 'filters', 'dialog', 'search', 'list', 'sortable'
EXPLORE_IMPORTANCE = 3  # with a form's checks: how a list sorts, pages and filters says as much as what a form refuses

# The page script's part that finds them; browser_actions.py runs it with the rest of the page survey
SURVEY_JS = r"""
    const label = e => (e.getAttribute('aria-label') || e.innerText || e.value || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    const shown = e => e.getClientRects().length > 0;
    const widgets = [];
    for (const list of document.querySelectorAll('[role=tablist]')) {
        const tabs = [...list.querySelectorAll('[role=tab]')].filter(shown);
        if (tabs.length >= 2) widgets.push({kind: 'tabs', name: label(list).slice(0, 40) || tabs.map(label).join(' / ').slice(0, 40),
            members: tabs.map(label), current: label(tabs.find(t => t.getAttribute('aria-selected') === 'true') || tabs[0])});
    }
    for (const t of document.querySelectorAll('table,[role=grid]')) {
        if (!shown(t)) continue;
        const headers = [...t.querySelectorAll('th,[role=columnheader]')].map(label).filter(Boolean).slice(0, 10);
        const rows = t.querySelectorAll('tbody tr,[role=row]').length;
        if (headers.length || rows >= 2) widgets.push({kind: 'table', name: headers.slice(0, 3).join(', ') || 'table', members: headers, rows});
    }
    // Pagination: the smallest group holding two or more links or buttons named only by a number, as shown or as "Page 2"
    const number = e => { const t = (e.innerText || '').trim(); if (/^\d{1,3}$/.test(t)) return t;
        const m = /^(?:page\s*)?(\d{1,3})$/i.exec((e.getAttribute('aria-label') || '').trim()); return m ? m[1] : ''; };
    const numbered = [...document.querySelectorAll('a,button')].filter(e => shown(e) && number(e));
    const holders = new Set(numbered.map(e => e.parentElement && e.parentElement.closest('nav,ul,ol,div,section') || e.parentElement));
    for (const h of holders) {
        if (!h || [...holders].some(o => o !== h && h.contains(o))) continue;
        const pages = [...h.querySelectorAll('a,button')].filter(shown);
        if (pages.filter(number).length >= 2 && pages.length <= 15) {
            // The page shown is marked by aria, or by a class token that is or ends in active, current or selected, like
            // item--page-selected, on it or its holder. "inactive" has no separator before it, so it isn't one
            const marked = e => e && (e.matches('[aria-current]:not([aria-current=false]),[aria-selected=true]')
                || String(e.className || '').split(/\s+/).some(t => /(^|[-_])(active|current|selected)$/.test(t)));
            const now = pages.find(e => marked(e) || marked(e.parentElement)) || h.querySelector('[aria-current],.active,.current');
            widgets.push({kind: 'pagination', name: 'pages', members: pages.map(e => number(e) || label(e)).filter(Boolean),
                current: now ? number(now) || number(now.querySelector('a,button') || now) : ''});
        }
    }
    // Filters: two or more checkboxes sharing a holder, outside any form with a submit button: they act at once, not when sent
    const boxes = [...document.querySelectorAll('input[type=checkbox]')].filter(shown);
    const groups = new Map();
    for (const b of boxes) { const g = b.closest('fieldset,ul,ol,div'); if (g) groups.set(g, [...(groups.get(g) || []), b]); }
    for (const [g, members] of groups) {
        const form = g.closest('form');
        if (members.length < 2 || (form && form.querySelector('[type=submit],button:not([type])'))) continue;
        const name = (g.querySelector('legend,h2,h3,h4,h5,h6') || {innerText: ''}).innerText.trim().slice(0, 40) || 'filters';
        widgets.push({kind: 'filters', name, members: members.map(b => label(b.closest('label') || b) || b.name).filter(Boolean)});
    }
    for (const d of document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]'))
        if (shown(d)) widgets.push({kind: 'dialog', name: label(d.querySelector('h1,h2,h3,[role=heading]') || d).slice(0, 40), members: []});
    for (const s of document.querySelectorAll('input[type=search],[role=searchbox],[role=search] input'))
        if (shown(s)) widgets.push({kind: 'search', name: s.getAttribute('aria-label') || s.placeholder || s.name || 'search', members: []});
    // A list sorted by dragging: two or more items shown side by side that each say they can be dragged
    const draggable = [...document.querySelectorAll('[draggable=true],[aria-grabbed],[data-sortable-item],.sortable-item')].filter(shown);
    const lists = new Map();
    for (const d of draggable) if (d.parentElement) lists.set(d.parentElement, [...(lists.get(d.parentElement) || []), d]);
    for (const [holder, items] of lists)
        if (items.length >= 2) widgets.push({kind: 'sortable', name: holder.getAttribute('aria-label') || 'list', members: items.map(label).filter(Boolean)});
"""


class Widgets:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def see(self, url: str, widgets: list[dict[str, Any]], items: list[str]) -> None:
        found = [*widgets, *([{'kind': LIST, 'name': 'items', 'members': [], 'count': len(items)}] if len(items) >= 3 else [])]
        for widget in found:
            details = {k: v for k, v in widget.items() if k not in ('kind', 'name', 'members')}
            self.db.execute(
                'INSERT INTO page_widgets VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) ON CONFLICT DO UPDATE SET members = excluded.members, '
                'details = excluded.details, seen = seen + 1, last_run = excluded.last_run',
                (self.website, page_type_of(url), widget['kind'], str(widget['name'])[:60], json.dumps(widget.get('members') or []), json.dumps(details),
                 self.memory.run, self.memory.run),
            )
        self.db.commit()

    def all(self) -> list[dict[str, Any]]:
        rows = self.db.execute('SELECT * FROM page_widgets WHERE website = ? ORDER BY page, kind', (self.website,))
        return [{**{k: r[k] for k in r.keys() if k != 'website'}, 'members': json.loads(r['members']), 'details': json.loads(r['details'])} for r in rows]

    def member_kinds(self) -> dict[tuple[str, str], str]:
        """(page, control name) -> the kind of component the control belongs to, like a numbered link in pagination."""
        return {(w['page'], str(m).strip().lower()): w['kind'] for w in self.all() for m in w['members']}

    def kinds_of(self, flows: list[Any]) -> dict[str, str]:
        """Each component the flows use -> its kind: the component it belongs to on that flow's page, else its ARIA role, else its
        tag, with the type for inputs (input:checkbox). How many kinds were explored is coverage of what the site can do."""
        members = self.member_kinds()
        props = {r['id']: json.loads(r['props']) for r in self.db.execute("SELECT id, props FROM nodes WHERE website = ? AND type = 'component'", (self.website,))}
        kinds = {}
        for flow in flows:
            for step in flow.steps:
                component, p = step.get('component'), props.get(step.get('component'), {})
                tag = str(p.get('tag') or '').lower()
                kinds[component] = members.get((flow.page, str(step.get('name') or '').strip().lower())) or str(p.get('role') or '') or (
                    f"{tag}:{str(p.get('type') or 'text').lower()}" if tag == 'input' else tag)
        return kinds

    def summary(self) -> list[str]:
        return [f"Component: {w['kind']} {w['name']!r} on {w['page']}" + (f" ({', '.join(w['members'][:5])})" if w['members'] else '') for w in self.all()[:12]]


def widget_flows(widgets: list[dict[str, Any]], controls: list[dict[str, Any]], proposed: Any) -> list[Any]:
    """The experiments each kind of component gets, as flows. proposed builds one: (goal, importance, steps, expect)."""
    # The control that acts, never a table cell or text with the same words, like a "2" in a "Seats left" column
    operable = [c for c in controls if not is_plain_text(c)]
    named = lambda name: next((c for c in operable if component_name(c).strip().lower() == str(name).strip().lower()), None)
    step = lambda control, value='': {'component': component_id(control), 'name': component_name(control), 'value': value}
    flows = []
    for widget in widgets:
        current = str(widget.get('current') or '').lower()
        if widget['kind'] == TABS:
            for tab in widget['members']:
                control = named(tab)
                if control is not None and tab.lower() != current:
                    flows.append(proposed(f"Open the {tab} tab of {widget['name']}", EXPLORE_IMPORTANCE, [step(control)], 'changes_content'))
        elif widget['kind'] == PAGINATION:
            # The next page after the one shown: what a list's paging does is learned from one step
            numbers = [m for m in widget['members'] if m.isdigit() and m != current]
            control = named(numbers[0]) if numbers else None
            if control is not None:
                flows.append(proposed(f'Go to page {numbers[0]} of the list', EXPLORE_IMPORTANCE + 1, [step(control)], 'changes_content'))
        elif widget['kind'] == SORTABLE:
            # The first item dropped on the second: whether the order changes, and stays, is what the list does
            first, second = (named(m) for m in (widget['members'][:2] + ['', ''])[:2])
            if first is not None and second is not None:
                flows.append(proposed(f"Drag {component_name(first)} onto {component_name(second)}", EXPLORE_IMPORTANCE,
                                      [{**step(first, str(component_id(second))), 'action': 'drag', 'to_name': component_name(second)}], 'changes_content'))
        elif widget['kind'] == FILTERS:
            control = named(widget['members'][0]) if widget['members'] else None
            if control is not None:
                flows.append(proposed(f"Filter by {widget['members'][0]}", EXPLORE_IMPORTANCE, [step(control, 'true')], 'changes_content'))
    for select in controls:
        options = [o.get('text') for o in select.get('options') or [] if o.get('text')]
        # A dropdown no submit button sends, like "Sort by", acts on the page at once: choosing another option shows what it does
        if str(select.get('tag_name')).lower() == 'select' and not select.get('scope') and len(options) >= 2:
            flows.append(proposed(f'Choose {options[1]} in {component_name(select)}', EXPLORE_IMPORTANCE, [step(select, options[1])], 'changes_content'))
    return flows
