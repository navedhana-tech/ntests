"""Both web drivers behind one door, so a browser test runs against each (docs/PLAYWRIGHT-MIGRATION.md, phase 0).

A test keeps its shape: `browser = await open_browser(kind)`, `driver_on(browser, gate, ...)`, `current_page(driver)` for
the page itself, `await close_browser(browser)`. A test the Playwright driver can't pass yet is listed in NOT_YET with what it
lacks; conftest.py marks it a strict xfail, so it comes off the list the moment it passes. The list only shrinks."""

from __future__ import annotations

from typing import Any

DRIVERS = ('browser-use', 'playwright')

# test id (file::test[driver]) -> what the Playwright driver lacks
NOT_YET: dict[str, str] = {
    'test_actionability.py::test_a_control_under_a_banner_is_refused_and_says_what_covers_it[playwright]':
        'covered controls: names the cover but not as a refusal, and does not close a notice that has a way out',
    'test_actionability.py::test_what_a_person_could_click_is_clicked[playwright-Far down-far-down]':
        'covered controls: names the cover but not as a refusal, and does not close a notice that has a way out',
    'test_actionability.py::test_what_a_person_could_click_is_clicked[playwright-I agree-agree]':
        'covered controls: names the cover but not as a refusal, and does not close a notice that has a way out',
    'test_actionability.py::test_what_a_person_could_click_is_clicked[playwright-In the shadow-in-shadow]':
        'reading: no controls in open shadow roots',
    'test_actionability.py::test_what_a_person_could_click_is_clicked[playwright-Under the spinner-under-spinner]':
        'covered controls: names the cover but not as a refusal, and does not close a notice that has a way out',
    'test_actionability.py::test_a_notice_with_a_way_out_is_closed_first_as_a_person_would[playwright]':
        'covered controls: names the cover but not as a refusal, and does not close a notice that has a way out',
    'test_browser_actions_more.py::test_a_list_sorted_by_dragging_is_reordered[playwright-pointer]':
        'acting: no drag',
    'test_browser_actions_more.py::test_a_list_sorted_by_dragging_is_reordered[playwright-html5]':
        'acting: no drag',
    'test_browser_actions_more.py::test_dragging_is_planned_for_a_sortable_list[playwright]':
        'reading: no widgets (sortable lists)',
    'test_browser_actions_more.py::test_a_download_is_an_effect_and_the_file_is_kept[playwright]':
        'downloads: the file is not saved and checked',
    'test_browser_actions_more.py::test_controls_in_iframes_are_read_and_used[playwright]':
        'reading: no controls inside iframes',
    'test_browser_actions_more.py::test_a_link_that_opens_a_new_tab_is_followed[playwright]':
        'tabs: a link to a new tab is not followed',
    'test_browser_control.py::test_double_and_right_clicks_reach_the_page[playwright]':
        'acting: no double or right click',
    'test_browser_control.py::test_the_edit_in_one_rows_is_used_when_a_step_names_the_row[playwright]':
        'reading: no row_text for controls in a table row',
    'test_page_visibility.py::test_hard_to_reach_controls_are_seen[playwright-frame-button]':
        'reading: no controls inside iframes',
    'test_page_visibility.py::test_hard_to_reach_controls_are_seen[playwright-lazy-button]':
        'reading: does not scroll to load the whole page',
    'test_page_visibility.py::test_hard_to_reach_controls_are_seen[playwright-shadow-button]':
        'reading: no controls in open shadow roots',
    'test_page_visibility.py::test_nameless_controls_are_kept_but_only_readable_ones_can_be_clicked[playwright]':
        'reading: nameless controls are dropped',
    'test_page_visibility.py::test_a_page_with_a_canvas_is_marked_as_hard_to_read[playwright]':
        'reading: no hard_to_read for canvas pages',
    'test_page_visibility.py::test_a_link_shown_only_on_hover_is_known_as_a_page_to_open[playwright]':
        'reading: no hidden_links',
    'test_page_visibility.py::test_the_check_reads_what_fields_really_hold[playwright]':
        'forms: no check_before_action with read-back of field values',
    'test_page_visibility.py::test_the_gate_stops_an_empty_submit_and_waits_for_a_late_button[playwright]':
        'forms: an empty required field does not stop a submit',
    'test_page_visibility.py::test_the_status_line_changes_nothing_the_agent_sees_or_does[playwright]':
        'no status line for a watched run',
    'test_page_visibility.py::test_what_the_browser_refuses_in_a_field_is_read_only_after_a_submit[playwright]':
        'forms: no field_problems',
    'test_page_visibility.py::test_a_page_reached_by_script_meets_the_same_rules_as_a_link[playwright]':
        'safety: a page reached by script is not left again',
    'test_page_visibility.py::test_what_the_server_is_sent_and_answers_is_recorded[playwright]':
        'signals: what an alert said is not part of the reply',
    'test_page_visibility.py::test_an_error_is_tied_to_the_field_whose_box_holds_it[playwright]':
        'forms: no text_around_fields',
    'test_page_visibility.py::test_a_normal_submit_waits_for_every_empty_field_unless_left_empty_on_purpose[playwright]':
        'forms: no _precondition_refusal',
    'test_page_visibility.py::test_the_repeated_items_of_a_page_are_read_in_order_and_navigation_is_not[playwright]':
        'reading: no items',
    'test_page_visibility.py::test_a_page_structure_is_read_without_its_navigation[playwright]':
        'reading: no structure',
    'test_page_visibility.py::test_what_a_page_declares_is_read_from_schema_org_and_its_tables[playwright]':
        'reading: no entities',
    'test_page_visibility.py::test_components_bigger_than_one_control_are_found_and_get_their_experiments[playwright]':
        'reading: no widgets',
}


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
