"""The agents' own pointer: it moves along a path, presses inside a control's box, and is never the computer's mouse."""

import asyncio
import re
from pathlib import Path

from qa_agents.drivers.base import CONTROL_COVERED, ActionResult
from qa_agents.drivers.cursor import Cursor, point_in_quad
from qa_agents.drivers.web import WebDriver, segment_keys

DRIVERS = Path(__file__).resolve().parents[1] / 'drivers'


def test_the_pointer_moves_along_an_eased_path_and_presses_inside_the_box():
    human, fast = Cursor('human', seed=1), Cursor('fast', seed=1)
    for cursor in (human, fast):
        cursor.arrived(10, 10)
        path = cursor.path(410, 310)
        assert path[-1] == (410, 310) and all(0 <= x <= 500 and 0 <= y <= 400 for x, y in path)
    assert len(human.path(800, 600)) >= 8 and len(fast.path(5, 5)) == 3, 'a person-paced pointer takes many small steps'
    assert human.key_pause() > 0 and fast.key_pause() == 0 and fast.settle_pause() == 0
    aims = {Cursor('fast', seed=n).aim() for n in range(5)}
    assert len(aims) > 1 and all(0.3 <= a <= 0.7 and 0.3 <= b <= 0.7 for a, b in aims), 'not always the dead centre'
    assert point_in_quad([0, 0, 100, 0, 100, 50, 0, 50], 0.5, 0.5) == (50, 25)


def test_dates_and_times_are_typed_part_by_part_as_the_field_shows_them():
    assert segment_keys('date', '2026-12-09') == '12092026'
    assert segment_keys('date', '2026-12-09', 'de-DE') == '09122026'
    assert segment_keys('time', '14:30') == '0230P' and segment_keys('time', '00:05') == '1205A'
    assert segment_keys('datetime-local', '2026-12-09T09:15') == '120920260915A'
    assert segment_keys('date', 'soon') == 'soon'


def test_clicks_typing_and_choices_go_through_the_pointer_and_keys_never_browser_use_or_script():
    driver = WebDriver(None, None)
    driver.tools = type('T', (), {'registry': type('R', (), {'registry': type('A', (), {'actions': {'click': 0, 'input': 0, 'select_dropdown': 0}})()})()})()
    used = []

    async def nothing(*a, **k):
        return None

    async def own(name):
        async def run(*a, **k):
            used.append(name)
            return ActionResult(True)
        return run
    driver._refusal_or_approval = driver._ready_or_cleared = driver.show_status = nothing
    driver._click, driver._input, driver._select = (asyncio.run(own(n)) for n in ('click', 'input', 'select'))
    driver.params_for = lambda action, control, value: {}
    for action in ('click', 'input', 'select_dropdown'):
        assert asyncio.run(driver._perform(action, {'tag_name': 'button', 'index': 1}, 'x', 'http://x/')).succeeded
    assert used == ['click', 'input', 'select']


def test_a_covered_control_is_named_and_never_clicked_through():
    driver = WebDriver(None, None)

    async def covered(control, **k):
        return ActionResult(False, refused=CONTROL_COVERED, deferred=True, error='covered by div#shield')
    pressed = []

    async def press(*a, **k):
        pressed.append(a)
    driver._aim, driver._press = covered, press
    result = asyncio.run(driver._click({'tag_name': 'button', 'ax_name': 'Save'}))
    assert result.refused == CONTROL_COVERED and 'div#shield' in result.error and not pressed


def test_the_drivers_never_use_the_computers_mouse_or_set_the_page_by_script():
    os_input = re.compile(r'^\s*(import|from)\s+(pyautogui|pynput|win32api|win32con|autoit|mouse|keyboard|ctypes)\b', re.M)
    for source in DRIVERS.glob('*.py'):
        text = source.read_text(encoding='utf-8')
        assert not os_input.search(text), f'{source.name} imports an OS-level input library'
        assert 'SendInput' not in text and 'SetCursorPos' not in text
    web = (DRIVERS / 'web.py').read_text(encoding='utf-8')
    code = '\n'.join(line for line in web.splitlines() if not line.strip().startswith('#'))
    assert not re.search(r'\.click\(\)|\.value\s*=[^=]|selectedIndex\s*=[^=]|\.checked\s*=[^=]', code), 'a click or value set by script'
