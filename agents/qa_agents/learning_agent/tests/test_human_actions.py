"""
What a person does without thinking, done by the driver: files to upload made by the type a field accepts, a downloaded file
checked as a person opening it would, and the actions the web driver declares.
"""

from __future__ import annotations

import zipfile

from qa_agents.learning_agent.flow_verdict import download_problem
from qa_agents.learning_agent.form_checks import form_checks
from qa_agents.learning_agent.sample_files import WRONG_FILE, forbidden_for, sample_for


def test_a_sample_file_is_of_a_type_the_field_accepts_and_the_wrong_one_of_a_type_it_does_not(tmp_path):
    assert sample_for('.png,.jpg,image/png', tmp_path).read_bytes().startswith(b'\x89PNG')
    assert sample_for('image/*', tmp_path).suffix in ('.png', '.jpg', '.jpeg', '.gif')
    assert sample_for('application/pdf', tmp_path).read_bytes().startswith(b'%PDF')
    assert sample_for('.csv', tmp_path).suffix == '.csv'
    assert sample_for('', tmp_path).suffix == '.png', 'a field that takes anything gets the first sample'
    assert zipfile.is_zipfile(sample_for('.zip', tmp_path))
    assert forbidden_for('.png,.jpg', tmp_path).suffix == '.exe'
    assert forbidden_for('', tmp_path) is None and forbidden_for('.exe,.png', tmp_path) is None, 'nothing is wrong to send'


def test_a_downloaded_file_is_checked_as_a_person_opening_it_would(tmp_path):
    good = tmp_path / 'report.csv'
    good.write_text('month,visits\nOctober,120\n')
    empty = tmp_path / 'empty.csv'
    empty.write_bytes(b'')
    fake_pdf = tmp_path / 'invoice.pdf'
    fake_pdf.write_text('<html>Error</html>')
    bad_json = tmp_path / 'data.json'
    bad_json.write_text('{nope')
    assert download_problem(good) == ''
    assert download_problem(empty) == 'it is empty'
    assert download_problem(fake_pdf) == 'it is not a .pdf file'
    assert download_problem(bad_json) == 'it is not valid JSON'
    assert download_problem(tmp_path / 'gone.csv') == 'it was not saved'


def test_a_file_field_that_names_its_types_is_checked_with_a_file_of_another_type():
    photo = {'tag_name': 'input', 'ax_name': 'Photo', 'attributes': {'type': 'file', 'accept': '.png,.jpg', 'name': 'photo'}}
    send = {'tag_name': 'button', 'ax_name': 'Upload', 'attributes': {'type': 'submit'}}
    checks = form_checks(send, [photo], lambda field: [], can_sign_in=False)
    wrong = [c for c in checks if WRONG_FILE in c.goal]
    assert len(wrong) == 1 and wrong[0].intent == 'negative' and wrong[0].steps[0]['value'] == WRONG_FILE
    anything = {**photo, 'attributes': {'type': 'file', 'name': 'photo'}}
    assert not [c for c in form_checks(send, [anything], lambda field: [], can_sign_in=False) if WRONG_FILE in c.goal]


def test_the_web_driver_declares_what_a_person_does():
    from qa_agents.tests.web_drivers import offline_driver

    capabilities = offline_driver().capabilities()
    assert {'hover', 'right_click', 'long_press', 'drag', 'scroll_to_end', 'switch_target', 'upload'} <= set(capabilities.actions)
    assert {'tabs', 'downloads', 'uploads', 'iframes', 'shadow_dom', 'infinite_scroll', 'read_back'} <= set(capabilities.signals)


def test_keyboard_only_reaches_with_tab_uses_with_keys_and_reports_what_it_cannot(tmp_path):
    import asyncio

    from qa_agents.drivers.base import NOT_BY_KEYBOARD
    from qa_agents.learning_agent.learning_memory import LearningMemory
    from qa_agents.tests.web_drivers import offline_driver

    driver = offline_driver()
    driver.keyboard_only = True
    pressed, state = [], {'reachable': True, 'changes_on': 'Enter'}

    async def focus(control):
        return state['reachable']

    async def key(name, modifiers=0):
        pressed.append(name)
        if name == state['changes_on']:
            state['changed'] = True

    async def fingerprint():
        return str(state.get('changed', False))
    driver._focus_by_keys, driver._key, driver._fingerprint = focus, key, fingerprint
    button = {'tag_name': 'button', 'ax_name': 'Save', 'attributes': {}}
    box = {'tag_name': 'input', 'ax_name': 'Agree', 'attributes': {'type': 'checkbox'}}
    run = lambda action, control: asyncio.run(driver._by_keyboard(action, control, '', 'http://x/form'))
    assert run('click', button).succeeded and pressed == ['Enter']
    pressed.clear(), state.update(changes_on='Space', changed=False)
    assert run('click', box).succeeded and pressed == ['Space'], 'a checkbox is ticked with Space'
    assert run('right_click', button).succeeded and pressed[-1] == 'F10', 'the context-menu key, Shift+F10'
    state.update(changes_on='nothing', changed=False)
    assert run('click', button).refused == NOT_BY_KEYBOARD, 'focused and deaf to Enter and Space'
    assert run('drag', button).refused == NOT_BY_KEYBOARD
    state['reachable'] = False
    assert run('click', {'tag_name': 'canvas', 'ax_name': 'Game', 'attributes': {}}).refused == NOT_BY_KEYBOARD
    found = driver.take_keyboard_findings()
    # An option of a list is reached with the arrow keys, not Tab: a note that it was not tried, never a sure fault
    assert run('click', {'tag_name': 'li', 'role': 'option', 'ax_name': 'Amsterdam', 'attributes': {}}).refused == NOT_BY_KEYBOARD
    assert [f['rule'] for f in driver.take_keyboard_findings()] == ['keyboard-arrow-item']
    assert [f['rule'] for f in found] == ['keyboard-no-response', 'keyboard-drag-only', 'keyboard-unreachable'] and not driver.keyboard_findings
    memory = LearningMemory(tmp_path, 'x')
    for finding in found:
        memory.quality.add_issue(finding.pop('page'), finding)
    assert [i['rule'] for i in memory.quality.latest()[0]['issues']] == ['keyboard-no-response', 'keyboard-drag-only', 'keyboard-unreachable']
    memory.close()



def test_keyboard_only_opens_a_read_only_picker_by_its_choices_showing_never_by_typing():
    import asyncio

    from qa_agents.drivers.base import NOT_BY_KEYBOARD
    from qa_agents.tests.web_drivers import offline_driver

    driver = offline_driver()
    driver.keyboard_only = True
    shown = {'count': 3, 'opens_on': None}
    typed = []

    async def focus(control):
        return True

    async def key(name, modifiers=0):
        if name == shown['opens_on']:
            shown['count'] = 34  # a calendar's days

    async def visible():
        return shown['count']

    async def read_only(control, script='', *args):
        return 'readOnly' in script

    async def type_into(control, value, way):
        typed.append(value)
    driver._focus_by_keys, driver._key, driver._visible_controls, driver._live_state, driver._type_into = focus, key, visible, read_only, type_into
    day = {'tag_name': 'input', 'ax_name': 'Day', 'attributes': {}}
    run = lambda action: asyncio.run(driver._by_keyboard(action, day, '2026-12-05', 'http://x/date'))
    assert run('input').refused == NOT_BY_KEYBOARD and not typed, 'a picker the keys do not open is a finding, and nothing is typed into it'
    shown['opens_on'] = 'Space'
    assert run('click').succeeded, 'its days showing on Space is it opening'
    assert driver.take_keyboard_findings()[0]['rule'] == 'keyboard-no-response'

def test_html_alone_proposes_dragging_a_sortable_list_and_opening_a_context_menu(tmp_path):
    from qa_agents.knowledge.memory_graph import component_id
    from qa_agents.learning_agent.explorer import structural_flows
    from qa_agents.learning_agent.learning_memory import LearningMemory

    item = lambda name: {'tag_name': 'li', 'ax_name': name, 'attributes': {'draggable': 'true'}, 'index': len(name)}
    tasks = [item('Write the report'), item('Call the client'), item('Book the room')]
    save = {'tag_name': 'button', 'ax_name': 'Save order', 'attributes': {}, 'index': 99}
    row = {'tag_name': 'tr', 'ax_name': 'report.pdf 12 KB', 'attributes': {'tabindex': '0', 'aria-haspopup': 'menu'}, 'index': 50}
    memory = LearningMemory(tmp_path, 'x')
    flows = {f.goal: f for f in structural_flows([*tasks, save, row], 'http://x/', memory)}
    memory.close()
    drag = flows['Drag Book the room onto Write the report and use Save order']
    assert drag.steps[0]['action'] == 'drag' and drag.steps[0]['value'] == str(component_id(tasks[0])) and drag.steps[1]['name'] == 'Save order'
    assert flows['Open the menu of report.pdf 12 KB'].steps[0]['action'] == 'right_click'


def test_vision_answers_are_read_as_a_point_and_no_vision_is_a_gap(monkeypatch):
    import asyncio

    from qa_agents.llm.vision import NO_VISION_GAP, parse_point, vision_from_env
    from qa_agents.tests.web_drivers import offline_driver

    assert parse_point('{"x": 800, "y": 700, "found": true}') == (0.8, 0.7)
    assert parse_point('<think>hm</think> The button is at (0.25, 0.5).') == (0.25, 0.5)
    assert parse_point('{"found": false}') is None and parse_point('no idea') is None and parse_point('{"x": 5000, "y": 2}') is None
    monkeypatch.delenv('VISION_LLM_BASE_URL', raising=False)
    assert vision_from_env() is None, 'never a hosted model unless its address is set'
    monkeypatch.setenv('VISION_LLM_BASE_URL', 'http://127.0.0.1:8080/v1/')
    assert vision_from_env().base_url == 'http://127.0.0.1:8080/v1'

    driver = offline_driver()
    clicks = []

    async def element(control):
        return object()

    async def box(element):
        return {'x': 0, 'y': 0, 'width': 20, 'height': 40}

    async def press_at(control, x, y):
        clicks.append((x, y))
        return True
    driver._element, driver._wheel_into_view, driver._press_at = element, box, press_at
    result = asyncio.run(driver._click_by_sight({'tag_name': 'canvas', 'ax_name': 'c'}, 'http://x/game'))
    assert result.succeeded and clicks == [(10, 20)], 'with no vision model, its middle'
    assert driver.take_gaps() == [('http://x/game', NO_VISION_GAP)] and driver.take_gaps() == []
