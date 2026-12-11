import pytest

pytest.importorskip("webview")  # the desktop window's package, not installed where only the backend is tested

from ntests.desktop import on_screen  # noqa: E402

AREA = (0, 0, 1920, 1080)


def test_keeps_a_place_on_screen():
    assert on_screen({'width': 1200, 'height': 700, 'x': 100, 'y': 80}, AREA) == {'width': 1200, 'height': 700, 'x': 100, 'y': 80}


def test_drops_a_place_saved_while_minimized():
    assert on_screen({'width': 1100, 'height': 680, 'x': -25600, 'y': -25600}, AREA) == {'width': 1100, 'height': 680}


def test_drops_a_place_on_an_unplugged_screen():
    assert on_screen({'width': 1100, 'height': 680, 'x': 2500, 'y': 100}, AREA) == {'width': 1100, 'height': 680}
