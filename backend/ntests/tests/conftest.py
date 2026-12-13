import pytest

from ntests import health


@pytest.fixture(autouse=True)
def _a_browser(monkeypatch):
    """The fake agent drives no browser, so a run's start needn't find one on the machine running the tests."""
    monkeypatch.setattr(health, 'find_browser', lambda: 'chrome')
