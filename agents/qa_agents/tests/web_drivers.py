"""The web driver behind one door for the browser tests: `browser = await open_browser(kind)`, `driver_on(browser, gate, ...)`,
`current_page(driver)` for the page itself, `await close_browser(browser)`. It ran each test on both drivers while the
Playwright driver replaced the browser-use one (docs/PLAYWRIGHT-MIGRATION.md); now there is one."""

from __future__ import annotations

from typing import Any

DRIVERS = ('playwright',)

# test id (file::test[driver]) -> what the driver lacks; conftest.py marks each a strict xfail. Empty since phase 2
NOT_YET: dict[str, str] = {}


async def open_browser(kind: str = 'playwright', downloads_path: Any = None) -> Any:
    """A headless browser, nothing open yet: a Playwright driver waiting for its gate."""
    from qa_agents.drivers.web_playwright import start_playwright_driver

    return await start_playwright_driver('about:blank', None, headless=True, downloads_path=downloads_path)  # the installed Chrome or Edge


def offline_driver(gate: Any = None, **options: Any) -> Any:
    """The driver with no browser behind it, for a test of its own logic: anything that reaches for the page fails."""
    from qa_agents.drivers.web_playwright import PlaywrightWebDriver

    class NoPage:
        def on(self, *_: Any) -> None:
            pass

    return driver_on(PlaywrightWebDriver('chromium', None, NoPage(), gate), gate, **options)


def downloaded(browser: Any) -> list[str]:
    """The files the browser downloaded so far."""
    return list(browser.downloads)


def driver_on(browser: Any, gate: Any, **options: Any) -> Any:
    """The driver on that browser, every action judged by `gate`, with the options set on it."""
    browser.safety_gate = gate
    for name, value in options.items():
        name = {'show_status': 'show_status_line'}.get(name, name)
        setattr(browser, name, list(value) if name == 'upload_files' else value)
    return browser


async def current_page(driver: Any) -> Any:
    """The page the driver works in, for a test to run a script there (`await page.evaluate(...)`)."""
    return driver.page


async def close_browser(browser: Any) -> None:
    await browser.close()
