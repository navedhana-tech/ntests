"""browser-use sends nothing out unless a person turns it on: no usage data, no cloud sync, no PyPI version check."""

from browser_use.config import CONFIG
from browser_use.telemetry.service import ProductTelemetry


def test_off_with_nothing_set(monkeypatch):
    for name in ('ANONYMIZED_TELEMETRY', 'BROWSER_USE_CLOUD_SYNC', 'BROWSER_USE_VERSION_CHECK'):
        monkeypatch.delenv(name, raising=False)
    assert CONFIG.ANONYMIZED_TELEMETRY is False
    assert CONFIG.BROWSER_USE_CLOUD_SYNC is False
    assert CONFIG.BROWSER_USE_VERSION_CHECK is False
    assert ProductTelemetry()._posthog_client is None


def test_on_when_asked_for(monkeypatch):
    monkeypatch.setenv('ANONYMIZED_TELEMETRY', 'true')
    assert CONFIG.ANONYMIZED_TELEMETRY is True
