"""Both web drivers behind one door, so a browser test runs against each (docs/PLAYWRIGHT-MIGRATION.md, phase 0).

A test keeps its shape: `browser = await open_browser(kind)`, `driver_on(browser, gate, ...)`, `current_page(driver)` for
the page itself, `await close_browser(browser)`. A test the Playwright driver can't pass yet is listed in NOT_YET with what it
lacks; conftest.py marks it a strict xfail, so it comes off the list the moment it passes. The list only shrinks."""

from __future__ import annotations

from typing import Any

DRIVERS = ('browser-use', 'playwright')

# test id (file::test[driver]) -> what the Playwright driver lacks
NOT_YET: dict[str, str] = {}


async def open_browser(kind: str, downloads_path: Any = None) -> Any:
    """A headless browser of `kind`, nothing open yet: a browser-use session, or a Playwright driver waiting for its gate."""
    if kind == 'browser-use':
        from browser_use.browser import BrowserProfile, BrowserSession

        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False, downloads_path=downloads_path))
        await session.start()
        return session
    if kind == 'playwright':
        from qa_agents.drivers.web_playwright import start_playwright_driver

        return await start_playwright_driver('about:blank', None, headless=True, downloads_path=downloads_path)  # the default: the installed Chrome or Edge
    raise ValueError(f'kind is one of {DRIVERS}')


def downloaded(browser: Any) -> list[str]:
    """The files the browser downloaded so far."""
    return list(getattr(browser, 'downloaded_files', None) or getattr(browser, 'downloads', None) or [])


def driver_on(browser: Any, gate: Any, **options: Any) -> Any:
    """The driver on that browser, every action judged by `gate`. Options the Playwright driver has no use for are kept on it,
    so a test of them fails there and is listed in NOT_YET."""
    from qa_agents.drivers.web import WebDriver
    from qa_agents.drivers.web_playwright import PlaywrightWebDriver

    if not isinstance(browser, PlaywrightWebDriver):
        return WebDriver(browser, gate, **options)
    browser.safety_gate = gate
    for name, value in options.items():
        name = {'show_status': 'show_status_line'}.get(name, name)  # the browser-use driver's own name for it
        setattr(browser, name, list(value) if name == 'upload_files' else value)
    return browser


async def current_page(driver: Any) -> Any:
    """The page the driver works in, for a test to run a script there (`await page.evaluate(...)`)."""
    page = getattr(driver, 'page', None)
    return page if page is not None else await driver.session.get_current_page()


async def close_browser(browser: Any) -> None:
    await (browser.kill() if hasattr(browser, 'kill') else browser.close())
