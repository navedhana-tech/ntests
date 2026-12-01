"""The memory graph other agents will rely on: what it learns, what it remembers, and how it stays honest."""

from __future__ import annotations

import pytest

from browser_use.knowledge.memory_graph import (
    LEADS_TO,
    NO_EFFECT,
    REVEALS,
    SHOWS,
    SiteMemory,
    component_id,
    confidence,
    page_type_of,
)


def button(name):
    return {'tag_name': 'button', 'role': 'button', 'ax_name': name, 'attributes': {}}


def link(name, href):
    return {'tag_name': 'a', 'role': 'link', 'ax_name': name, 'attributes': {'href': href}}


@pytest.fixture
def memory(tmp_path):
    site = SiteMemory(tmp_path, 'site-1')
    yield site
    site.close()


def test_identity_survives_renders_and_groups_pages():
    assert component_id({**button('Save'), 'index': 1}) == component_id({**button('save'), 'index': 99})
    assert component_id({'tag_name': 'svg', 'attributes': {}}) is None
    assert component_id(link('A', '/product/12')) == component_id(link('A', '/product/99'))
    assert page_type_of('http://x/product/01M697KKYW9C8HY4GAQA0HDN73?a=1') == '/product/{id}'
    assert page_type_of('http://x/') == '/'


def test_learns_what_an_action_reveals_hides_and_where_it_leads(memory):
    menu, item = button('Categories'), link('Tools', '/tools')
    learned = memory.record_action(menu, 'http://x/', 'http://x/', [menu], [menu, item])
    assert any(REVEALS in edge for edge in learned.new_edges)
    effects = memory.known_effects(menu)['effects']
    assert effects[0]['relation'] == REVEALS and effects[0]['target'] == 'Tools'

    memory.record_action(item, 'http://x/', 'http://x/tools', [menu, item], [])
    assert any(e['relation'] == LEADS_TO for e in memory.known_effects(item)['effects'])
    assert memory.path_to_page('http://x/', '/tools') is None or memory.path_to_page('http://x/', '/tools') == []


def test_a_control_that_does_nothing_is_remembered(memory):
    filler = button('Decor')
    memory.record_action(filler, 'http://x/', 'http://x/', [filler], [filler])
    assert memory.known_effects(filler)['effects'][0]['relation'] == NO_EFFECT
    assert memory.known_effects(filler)['tried'] == 1


def test_knowledge_survives_between_runs_and_firms_up(tmp_path):
    menu, item = button('Categories'), link('Tools', '/tools')
    first = SiteMemory(tmp_path, 's')
    first.record_action(menu, 'http://x/', 'http://x/', [menu], [menu, item])
    first.finish_run()
    first.close()

    second = SiteMemory(tmp_path, 's')
    assert second.run == 2
    before = second.known_effects(menu)['effects'][0]['confidence']
    learned = second.record_action(menu, 'http://x/', 'http://x/', [menu], [menu, item])
    assert not learned.new_edges and not learned.surprises
    assert second.known_effects(menu)['effects'][0]['confidence'] > before
    assert [r['run'] for r in second.run_history()] == [1, 2]
    second.close()


def test_firm_knowledge_that_stops_holding_is_a_surprise(memory):
    menu, item = button('Categories'), link('Tools', '/tools')
    for _ in range(4):
        memory.record_action(menu, 'http://x/', 'http://x/', [menu], [menu, item])
    learned = memory.record_action(menu, 'http://x/', 'http://x/', [menu], [menu])
    assert learned.surprises and 'REVEALS' in learned.surprises[0]
    assert memory.known_effects(menu)['effects'][0]['confidence'] < confidence(5, 0)
    assert '## Surprises' in memory.report()


def test_a_first_sighting_is_not_firm_enough_to_be_a_surprise(memory):
    menu, item = button('Categories'), link('Tools', '/tools')
    memory.record_action(menu, 'http://x/', 'http://x/', [menu], [menu, item])
    assert not memory.record_action(menu, 'http://x/', 'http://x/', [menu], [menu]).surprises


def test_gaps_name_what_to_do_next(memory):
    open_page, go_cart = button('Refresh'), link('Cart', '/cart')
    memory.see_page('http://x/', 'Home', [open_page, go_cart])
    gaps = memory.gaps()
    assert gaps['unopened_pages'][0]['page'] == '/cart' and gaps['unopened_pages'][0]['url'] == 'http://x/cart'
    assert memory.opens_unseen_page(go_cart)
    assert gaps['untested_pages'][0]['controls'] == ['Refresh'], 'the link is a page gap, not a control gap'

    memory.see_page('http://x/cart', 'Cart', [])
    memory.record_action(open_page, 'http://x/', 'http://x/', [open_page], [open_page])
    after = memory.gaps()
    assert not after['unopened_pages'] and not after['untested_pages']
    assert not memory.opens_unseen_page(go_cart)


def test_messages_and_apis_link_to_what_caused_them(memory):
    send = button('Send')
    memory.see_messages(send, ['Email format is invalid', 'x', 'a' * 500])
    memory.see_api_call(send, 'POST', 'http://x/api/messages/55', 201)
    effects = memory.known_effects(send)['effects']
    assert [e['target'] for e in effects if e['relation'] == SHOWS] == ['Email format is invalid']
    assert any(e['target'] == 'POST /api/messages/{id}' for e in effects)
    assert memory.stats()['messages'] == 1 and memory.stats()['apis'] == 1


def test_sites_do_not_mix(tmp_path):
    one, two = SiteMemory(tmp_path, 'one'), SiteMemory(tmp_path, 'two')
    one.see_page('http://one/', 'One', [button('Only here')])
    assert two.stats()['pages'] == 0 and not two.known_effects(button('Only here'))['known']
    assert two.run == 1
    one.close()
    two.close()


def test_other_agents_can_use_it_as_a_graph_and_read_a_report(memory):
    menu, item = button('Categories'), link('Tools', '/tools')
    memory.see_page('http://x/', 'Home', [menu, item])
    memory.record_action(menu, 'http://x/', 'http://x/', [menu], [menu, item])
    graph = memory.to_networkx()
    assert graph.nodes[component_id(menu)]['tried'] == 1
    assert any(data['relation'] == REVEALS for _, _, data in graph.edges(data=True))
    report = memory.report()
    for section in ('## Learning by run', '## Learned relationships', '## Gaps to fill next'):
        assert section in report
    assert 'opened' in memory.context_for('http://x/', [])
    assert memory.describe_option(menu).startswith('reveals')
    assert memory.describe_option(item) == 'opens a page not seen yet'


def test_a_large_site_stays_fast(memory):
    import time

    started = time.perf_counter()
    for page in range(300):
        memory.see_page(f'http://x/section{page}/', f'Page {page}', [button(f'Control {page}-{i}') for i in range(30)])
    assert time.perf_counter() - started < 60
    started = time.perf_counter()
    memory.gaps()
    memory.stats()
    assert time.perf_counter() - started < 5
    assert memory.stats()['components'] == 9000


def test_a_stable_id_outlasts_a_name_that_arrives_late():
    late = {'tag_name': 'a', 'ax_name': '', 'attributes': {'id': 'delete-account', 'href': '/delete-account'}}
    named = {'tag_name': 'a', 'ax_name': 'Delete account', 'attributes': {'id': 'delete-account', 'href': '/delete-account'}}
    assert component_id(late) == component_id(named)
    generated = {'tag_name': 'a', 'ax_name': 'Save', 'attributes': {'id': 'el-48213'}}
    assert component_id(generated) == component_id({'tag_name': 'a', 'ax_name': 'Save', 'attributes': {'id': 'el-90211'}}), 'generated ids change between renders'


def test_blocked_things_are_not_gaps(memory):
    danger, other = link('Delete account', '/delete-account'), button('Decor')
    memory.see_page('http://x/', 'Home', [danger, other])
    memory.mark_blocked('page:/delete-account')
    memory.mark_blocked(component_id(other))
    gaps = memory.gaps()
    assert not gaps['unopened_pages']
    assert all('Decor' not in g['controls'] for g in gaps['untested_pages'])


def test_page_names_are_not_urls(memory):
    memory.see_page('http://x:8000/about', 'x:8000/about', [])
    assert memory.node('page:/about')['name'] == '/about'
    memory.name_page('http://x:8000/about', 'About us')
    assert memory.node('page:/about')['name'] == 'About us'
    memory.see_page('http://x:8000/about', 'A stale title', [])
    assert memory.node('page:/about')['name'] == 'About us'


def test_another_page_of_the_same_kind_is_navigation_not_reveal(memory):
    card, other = link('Hammer', '/product/1'), link('Saw', '/product/2')
    memory.record_action(card, 'http://x/product/9', 'http://x/product/1', [card], [card, other])
    effects = memory.known_effects(card)['effects']
    assert [e['relation'] for e in effects] == [LEADS_TO]


def test_entering_a_value_never_marks_a_field_as_useless(memory):
    field = {'tag_name': 'input', 'ax_name': 'Email', 'attributes': {'id': 'email'}}
    memory.record_action(field, 'http://x/', 'http://x/', [field], [field], action_type='input')
    assert not memory.known_effects(field)['effects']
    assert memory.known_effects(field)['tried'] == 1


def test_control_labels_are_not_messages_and_titles_come_from_the_loaded_page(memory):
    menu, item = button('Categories'), link('Tools', '/tools')
    memory.see_page('http://x/login', 'Stale title of the previous page', [menu, item])
    assert memory.node('page:/login')['name'] == '/login'
    memory.name_page('http://x/login', 'Login')
    assert memory.node('page:/login')['name'] == 'Login'
    memory.see_messages(menu, ['Tools', 'Saved'])
    assert [e['target'] for e in memory.known_effects(menu)['effects'] if e['relation'] == SHOWS] == ['Saved']


def test_a_control_that_changes_the_whole_page_is_not_repeated(memory):
    switch = button('DE')
    english = [switch, *[button(f'English {i}') for i in range(10)]]
    german = [switch, *[button(f'Deutsch {i}') for i in range(10)]]
    learned = memory.record_action(switch, 'http://x/', 'http://x/', english, german)
    assert not learned.new_edges, 'every label changing is not a set of relationships'
    assert memory.known_effects(switch)['blocked']
    assert memory.node(component_id(switch))['props']['changes_whole_page'] == 1

    menu = button('Menu')
    memory.record_action(menu, 'http://x/', 'http://x/', [menu, *english], [menu, *english, button('Item')])
    assert not memory.known_effects(menu).get('blocked')


def test_a_switch_that_only_renames_controls_is_also_spotted(memory):
    switch = button('DE')
    english = [switch, *[{'tag_name': 'a', 'ax_name': f'Item {i}', 'attributes': {'data-test': f'nav-{i}'}} for i in range(6)]]
    german = [switch, *[{'tag_name': 'a', 'ax_name': f'Artikel {i}', 'attributes': {'data-test': f'nav-{i}'}} for i in range(6)]]
    memory.record_action(switch, 'http://x/', 'http://x/', english, german)
    assert memory.known_effects(switch)['blocked']


def test_decoration_that_appears_is_not_something_a_control_reveals(memory):
    save = button('Save')
    spinner = {'tag_name': 'div', 'ax_name': 'unnamed div spinner 1', 'unnamed': True, 'attributes': {'class': 'spinner'}}
    box = {'tag_name': 'input', 'ax_name': 'unnamed input 2', 'unnamed': True, 'attributes': {'type': 'text'}}
    toast = button('Undo')
    memory.record_action(save, 'http://x/', 'http://x/', [save], [save, spinner, box, toast])
    revealed = {e['dst'] for e in memory.edges_from(component_id(save), REVEALS)}
    assert revealed == {component_id(box), component_id(toast)}, 'the spinner is decoration; a field with no label is still a field'
