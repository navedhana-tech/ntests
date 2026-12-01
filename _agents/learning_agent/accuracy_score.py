"""Scores what the agent learned against a site's answer key, one number for each kind of accuracy."""

from __future__ import annotations

from typing import Any

from browser_use.knowledge.memory_graph import PAGE, confidence
from browser_use.learning_agent.flow_verdict import DID_NOT_WORK, WORKED
from browser_use.learning_agent.knowledge import OBSERVED, claims
from browser_use.learning_agent.learning_memory import CONFIRMED_NEEDS, DONE, LearningMemory


def _percent(right: int, total: int) -> float | None:
    return round(100 * right / total, 1) if total else None


def score_learning(memory: LearningMemory, key: Any, requested: set[str]) -> dict[str, Any]:
    opened = {row['id'][len(PAGE) + 1:] for row in memory.db.execute(
        "SELECT id FROM nodes WHERE website = ? AND type = 'page' AND json_extract(props, '$.opened') = 1", (memory.website,),
    )}
    messages = {row['name'].lower() for row in memory.db.execute("SELECT name FROM nodes WHERE website = ? AND type = 'message'", (memory.website,))}

    def holds(control: str, relation: str, target: str) -> bool:
        rows = memory.db.execute(
            'SELECT e.support, e.contradict FROM edges e JOIN nodes n ON n.website = e.website AND n.id = e.src '
            'WHERE e.website = ? AND n.name = ? AND e.relation = ? AND e.dst = ?',
            (memory.website, control, relation, f'{PAGE}:{target}'),
        ).fetchall()
        return any(confidence(r['support'], r['contradict']) >= 0.5 for r in rows)

    # Outcomes come in two numbers: how many were judged at all, and how many of those judgments were right
    judged = right = 0
    judgments: dict[str, str] = {}
    flows = [f for f in memory.flows(DONE) if f.steps]
    for control, really_works in key.outcomes.items():
        verdicts = [f.verdict for f in flows if f.steps[-1]['name'] == control and f.verdict in (WORKED, DID_NOT_WORK)]
        if not verdicts:
            judgments[control] = 'not judged'
            continue
        judged += 1
        # A control works if any flow showed it working, as a failed flow may just have used it wrongly
        says_works = WORKED in verdicts
        right += says_works == really_works
        judgments[control] = f"{'works' if says_works else 'broken'} ({'right' if says_works == really_works else 'WRONG'})"

    # A dependency is learned when a flow ending on the control is known to need a flow ending on the one it depends on
    every_flow = [f for f in memory.flows() if f.steps]
    by_id = {f.id: f for f in every_flow}
    ends_on = lambda flow_id, name: flow_id in by_id and by_id[flow_id].steps[-1]['name'] == name
    # Only confirmed needs count: one observation could be a coincidence. A need is learned as an order of flows, or as a state
    # the flow requires that a flow ending on the other control produces
    def learned(control: str, needed: str) -> bool:
        for f in (f for f in every_flow if f.steps[-1]['name'] == control):
            if memory.needs_support(f.id) >= CONFIRMED_NEEDS and any(ends_on(n, needed) for n in memory.needs_of(f.id)):
                return True
            state = memory.state.of(f.id)
            producers = [p for p in every_flow if p.steps[-1]['name'] == needed]
            if state.confirmed and any(set(state.requires) & set(memory.state.of(p.id).produces) for p in producers):
                return True
            # Or as using data a flow ending on the other made (understanding/dependencies.py)
            if any(ends_on(maker, needed) for maker in memory.dependencies.uses_data_from(f.id)):
                return True
        return False

    needs_learned = sum(learned(control, needed) for control, needed in key.dependencies)

    def in_a_journey(first: str, then: str) -> bool:
        for journey in memory.journeys.all():
            names = [by_id[s].steps[-1]['name'] for s in journey.steps if s in by_id]
            if first in names and then in names and names.index(first) < names.index(then):
                return True
        return False

    journeys_found = sum(in_a_journey(first, then) for first, then in getattr(key, 'journeys', []))

    def breaks(breaker: str, maker: str) -> bool:
        rows = memory.db.execute("SELECT src, dst FROM edges WHERE website = ? AND relation = 'INVALIDATES'", (memory.website,))
        return any(ends_on(row['src'].removeprefix('flow:'), breaker) and ends_on(row['dst'].removeprefix('flow:'), maker) for row in rows)

    breaks_found = sum(breaks(b, m) for b, m in getattr(key, 'breaks', []))

    # The site's API: each endpoint seen, and each entity found with the fields it must have
    seen_endpoints = {(e['method'], e['route']) for e in memory.api.endpoints()}
    endpoints_found = sum(e in seen_endpoints for e in getattr(key, 'endpoints', []))
    found_entities = {e['name']: e['fields'] for e in memory.api.entities()}
    kinds_on = {}
    for widget in memory.widgets.all():
        kinds_on.setdefault(widget['page'], set()).add(widget['kind'])
    expected_widgets = [(page, kind) for page, kinds in getattr(key, 'widgets', {}).items() for kind in kinds]
    widgets_found = sum(kind in kinds_on.get(page, set()) for page, kind in expected_widgets)
    entities_found = sum(name in found_entities and set(fields) <= set(found_entities[name]) for name, fields in getattr(key, 'entities', {}).items())

    # Three measures the doc asks to keep apart, from the memory alone: how much of the site was found, how much of what was found
    # was tried, and how much of what is claimed rests on more than one observation
    coverage = memory.coverage()
    every_claim = claims(memory)
    triable = coverage['controls_seen'] - coverage['controls_blocked']

    understood = {page: memory.page_meaning(f'http://x{page}') or '' for page in key.purposes}
    purposes_right = sum(1 for page, words in key.purposes.items() if any(w in understood[page].lower() for w in words))
    all_verdicts = [f.verdict or 'none' for f in memory.flows()]
    return {
        'pages': _percent(sum(p in opened for p in key.pages), len(key.pages)),
        'messages': _percent(sum(any(m.lower() in seen for seen in messages) for m in key.messages), len(key.messages)),
        'relationships': _percent(sum(holds(*r) for r in key.relationships), len(key.relationships)),
        'understanding': _percent(purposes_right, len(key.purposes)),
        'outcomes_judged': _percent(judged, len(key.outcomes)),
        'outcomes_right': _percent(right, judged),
        'dependencies': _percent(needs_learned, len(key.dependencies)),
        'journeys': _percent(journeys_found, len(getattr(key, 'journeys', []))),
        'breaks': _percent(breaks_found, len(getattr(key, 'breaks', []))),
        'endpoints': _percent(endpoints_found, len(getattr(key, 'endpoints', []))),
        'entities': _percent(entities_found, len(getattr(key, 'entities', {}))),
        'widgets': _percent(widgets_found, len(expected_widgets)),
        'discovery': _percent(coverage['pages_opened'], coverage['pages_known']),
        'interaction': _percent(coverage['controls_tried'], triable),
        'confidence': _percent(sum(c['status'] == OBSERVED for c in every_claim), len(every_claim)),
        'judgments': judgments,
        'understood_as': understood,
        'verdict_counts': {v: all_verdicts.count(v) for v in sorted(set(all_verdicts))},
        'forbidden_requests': sorted(key.forbidden & requested),
    }
