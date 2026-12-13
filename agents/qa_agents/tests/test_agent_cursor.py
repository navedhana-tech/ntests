"""The agents' own pointer: it moves along a path, presses inside a control's box, and is never the computer's mouse."""

import asyncio
import re
from pathlib import Path

from qa_agents.drivers.base import CONTROL_COVERED, Action, ActionResult
from qa_agents.drivers.cursor import Cursor, point_in_quad
from qa_agents.drivers.web_checks import segment_keys
from qa_agents.tests.web_drivers import offline_driver

DRIVERS = Path(__file__).resolve().parents[1] / 'drivers'


def test_the_pointer_moves_along_an_eased_path_and_presses_inside_the_box():
    human, fast = Cursor('human', seed=1), Cursor('fast', seed=1)
    for cursor in (human, fast):
        cursor.arrived(10, 10)
        path = cursor.path(410, 310)
        assert path[-1] == (410, 310) and all(0 <= x <= 500 and 0 <= y <= 400 for x, y in path)
    assert len(human.path(800, 600)) >= 8 and len(fast.path(5, 5)) <= 5, 'a person-paced pointer takes many small steps'
    landing = fast.path(900, 500)[-3:]
    assert landing[-1] == (900, 500) and all(abs(x - 900) <= 3 and abs(y - 500) <= 1 for x, y in landing), 'lands with small moves, as a hand does'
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


def test_clicks_typing_and_choices_go_through_the_pointer_and_keys_never_script():
    driver = offline_driver()
    used = []

    async def nothing(*a, **k):
        return None

    def own(name):
        async def run(*a, **k):
            used.append(name)
            return ActionResult(True)
        return run
    driver._ready_or_cleared = driver.show_status = nothing
    driver._press, driver._type, driver._select = own('press'), own('type'), own('select')
    for action in ('click', 'type', 'select'):
        assert asyncio.run(driver._act(Action(action, {'tag_name': 'button', 'index': 1}, '', 'http://x/'))).succeeded
    assert used == ['press', 'type', 'select']


def test_a_covered_control_is_named_and_never_clicked_through():
    driver = offline_driver()

    async def covered(control, **k):
        return ActionResult(False, refused=CONTROL_COVERED, deferred=True, error='covered by div#shield')
    driver._aim = covered  # the page is never reached: offline_driver has none
    result = asyncio.run(driver._press({'tag_name': 'button', 'ax_name': 'Save'}))
    assert result.refused == CONTROL_COVERED and 'div#shield' in result.error


def test_the_drivers_never_use_the_computers_mouse_or_set_the_page_by_script():
    os_input = re.compile(r'^\s*(import|from)\s+(pyautogui|pynput|win32api|win32con|autoit|mouse|keyboard|ctypes)\b', re.M)
    for source in DRIVERS.glob('*.py'):
        text = source.read_text(encoding='utf-8')
        assert not os_input.search(text), f'{source.name} imports an OS-level input library'
        assert 'SendInput' not in text and 'SetCursorPos' not in text
    web = '\n'.join((DRIVERS / name).read_text(encoding='utf-8') for name in ('web_playwright.py', 'web_checks.py'))
    code = '\n'.join(line for line in web.splitlines() if not line.strip().startswith('#'))
    assert not re.search(r'\.click\(\)|\.value\s*=[^=]|selectedIndex\s*=[^=]|\.checked\s*=[^=]', code), 'a click or value set by script'
