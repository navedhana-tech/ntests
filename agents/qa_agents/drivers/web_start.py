"""How a run starts its browser: the Playwright driver, with what the run asked of it."""

from __future__ import annotations

from pathlib import Path
from typing import Any


async def start_web_driver(url: str, gate: Any, *, headless: bool, files_dir: Any, downloads_path: Any, storage_state: Any = None,
                           allow_forms: bool = False, upload_files: list[str] | None = None, approvals: Any = None,
                           keyboard_only: bool = False, vision: Any = None, pace: str | None = None) -> Any:
    """A browser of its own on the site, every page load guarded and every call recorded. Its close() ends the browser.
    `files_dir` is the agent's own folder, where it makes the sample files a file field is tested with."""
    from qa_agents.drivers.web_playwright import start_playwright_driver

    driver = await start_playwright_driver(url, gate, headless=headless, storage_state=storage_state, allow_forms=allow_forms,
                                           upload_files=upload_files, downloads_path=downloads_path, pace=pace)
    driver.approvals, driver.keyboard_only, driver.vision = approvals, keyboard_only, vision
    driver.files_dir = Path(files_dir) if files_dir else None
    driver.show_status_line = not headless  # a watched run says what it is doing; a headless one has no one to tell
    return driver
