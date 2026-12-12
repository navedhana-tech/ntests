"""The web driver a run uses: the Playwright driver, unless QA_WEB_DRIVER=browser-use asks for the old one. That switch is
kept for one release, in case a site regresses (docs/PLAYWRIGHT-MIGRATION.md, phase 4)."""

from __future__ import annotations

import os
from typing import Any

DRIVERS = ('playwright', 'browser-use')


def chosen_driver() -> str:
    name = (os.getenv('QA_WEB_DRIVER') or 'playwright').strip().lower()
    if name not in DRIVERS:
        raise ValueError(f'QA_WEB_DRIVER is one of {", ".join(DRIVERS)}, not {name!r}')
    return name


async def start_web_driver(url: str, gate: Any, *, headless: bool, files_dir: Any, downloads_path: Any, storage_state: Any = None,
                           allow_forms: bool = False, allow_scripts: bool = False, upload_files: list[str] | None = None,
                           extraction_llm: Any = None, approvals: Any = None, keyboard_only: bool = False, vision: Any = None,
                           pace: str | None = None) -> Any:
    """A browser of its own on the site, every page load guarded and every call recorded. Its close() ends the browser.

    The Playwright driver has no browser-use tools, so `files_dir` and `extraction_llm` (browser-use's file and extract
    actions) and `allow_scripts` (its evaluate action) change nothing there."""
    if chosen_driver() == 'browser-use':
        from qa_agents.drivers.web import start_web_driver as start_browser_use

        return await start_browser_use(url, gate, headless=headless, files_dir=files_dir, downloads_path=downloads_path,
                                       storage_state=storage_state, allow_forms=allow_forms, allow_scripts=allow_scripts,
                                       upload_files=upload_files, extraction_llm=extraction_llm, approvals=approvals,
                                       keyboard_only=keyboard_only, vision=vision, pace=pace)
    from qa_agents.drivers.web_playwright import start_playwright_driver

    driver = await start_playwright_driver(url, gate, headless=headless, storage_state=storage_state, allow_forms=allow_forms,
                                           upload_files=upload_files, downloads_path=downloads_path, pace=pace)
    driver.approvals, driver.keyboard_only, driver.vision = approvals, keyboard_only, vision
    driver.show_status_line = not headless  # a watched run says what it is doing; a headless one has no one to tell
    return driver
