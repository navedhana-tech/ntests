"""
The widget site's answer key holds: over HTTP, its server-side parts work and record use; in a real browser driven by a script,
as a person would use them, every widget but the CAPTCHA is used, and each planted bug shows.
"""

from __future__ import annotations

import email
import re
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

import pytest

from qa_agents.learning_agent.tests.widget_site import BUGS, DEMO, PNG, TOTP_SECRET, WIDGETS, RunningWidgetSite, WidgetSite, totp


@pytest.fixture
def site(tmp_path):
    widgets = WidgetSite(tmp_path / 'mail')
    running = RunningWidgetSite(widgets)
    running.start()
    yield widgets, running.url
    running.stop()


def _open(opener, url, data=None, headers=None):
    try:
        response = opener.open(urllib.request.Request(url, data=data, headers=headers or {}))
        return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_totp_is_the_standard_algorithm():
    assert totp('GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ', at=59, digits=8) == '94287082'  # RFC 6238, appendix B


def test_every_page_is_there_and_the_server_parts_record_use(site):
    widgets, url = site
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    assert all(_open(opener, url + w.page.lstrip('/'))[0] == 200 for w in WIDGETS.values())
    assert _open(opener, url + 'files/report.csv')[1].startswith(b'month,visits')
    boundary = 'xyz'
    upload = lambda name, data: (f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="{name}"\r\n'
                                 f'Content-Type: application/octet-stream\r\n\r\n').encode() + data + f'\r\n--{boundary}--\r\n'.encode()
    multipart = {'Content-Type': f'multipart/form-data; boundary={boundary}'}
    assert _open(opener, url + 'upload', upload('photo.png', PNG), multipart)[0] == 200
    assert _open(opener, url + 'upload', upload('tool.exe', b'MZ'), multipart)[0] == 422
    widgets.bugs = {'upload_accepts_forbidden'}
    assert _open(opener, url + 'upload', upload('tool.exe', b'MZ'), multipart)[0] == 200
    # Sign-up: the code goes to the mail sink, and only that code confirms the account
    assert _open(opener, url + 'signup', b'email=new%40widgets.test&password=Long-pass-1')[0] == 200
    mail = email.message_from_bytes(next(widgets.mail_dir.glob('*.eml')).read_bytes())
    code = re.search(r'\b(\d{6})\b', mail.get_payload()).group(1)
    assert _open(opener, url + 'signup/confirm', b'email=new%40widgets.test&code=000000' if code != '000000' else b'')[0] == 422
    assert _open(opener, url + 'signup/confirm', f'email=new%40widgets.test&code={code}'.encode())[0] == 200
    # Two-factor sign-in with the authenticator's code
    _open(opener, url + 'signin-2fa', f'email={DEMO[0]}&password={DEMO[1]}'.encode())
    status, page = _open(opener, url + 'signin-2fa/code', f'code={totp(TOTP_SECRET)}'.encode())
    assert status == 200 and b'Signed in as demo@widgets.test' in page
    assert {'used:download', 'used:upload', 'used:email_code_signup', 'used:totp_signin'} <= set(widgets.events)


def _use_every_widget(page, url, mail_dir):
    """A person's way through each widget, with a script: what the agents must learn to do."""
    page.goto(url + 'hover')
    box = page.locator('text=Menu (point at it)').bounding_box()
    page.mouse.move(box['x'] + 5, box['y'] + 5)
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, steps=5)  # a pointer that moves over it
    page.click('text=Reports')
    page.goto(url + 'context')
    page.click('text=report.pdf', button='right')
    page.click('text=Archive')
    page.wait_for_selector('text=report.pdf', state='attached')
    page.wait_for_timeout(300)
    page.goto(url + 'reorder')
    page.drag_and_drop('text=Book the room', 'text=Write the report')
    page.click('text=Save order')
    page.wait_for_selector('text=Saved order')
    page.goto(url + 'newtab')
    with page.context.expect_page() as tab:
        page.click('text=Read the terms')
    tab.value.wait_for_load_state()
    tab.value.close()
    page.goto(url + 'popup')
    with page.expect_popup() as popup:
        page.click('text=Confirm in a window')
    popup.value.click('button:has-text("Confirm order")')
    popup.value.wait_for_selector('text=confirmed')
    popup.value.close()
    page.goto(url + 'download')
    with page.expect_download() as download:
        page.click('text=Download the report')
    size = len(Path(download.value.path()).read_bytes())
    page.goto(url + 'upload')
    page.set_input_files('input[type=file]', files=[{'name': 'photo.png', 'mimeType': 'image/png', 'buffer': PNG}])
    page.click('button:has-text("Upload")')
    page.goto(url + 'iframe')
    frame = page.frame_locator('iframe')
    frame.locator('input[name=name]').fill('Ada')
    frame.locator('text=Send feedback').click()
    page.wait_for_timeout(300)
    page.goto(url + 'shadow')
    page.fill('subscribe-box >> input', 'ada@example.com')  # Playwright's CSS goes through open shadow roots
    page.click('subscribe-box >> text=Join')
    page.wait_for_timeout(300)
    page.goto(url + 'editor')
    page.click('#note')
    page.keyboard.type('Remember the milk')
    page.click('text=Save note')
    page.wait_for_selector('text=Saved note')
    page.goto(url + 'canvas')
    page.mouse.click(*(lambda b: (b['x'] + 285, b['y'] + 130))(page.locator('canvas').bounding_box()))
    page.wait_for_selector('text=Started')
    page.goto(url + 'date')
    page.click('#when')
    page.click('#days button[data-d="2026-12-15"]')
    page.click('#book')
    page.wait_for_selector('text=Booked for')
    page.goto(url + 'combo')
    page.type('#city', 'Pa')
    page.click('[role=option]:has-text("Paris")')
    page.click('text=Ship here')
    page.wait_for_selector('text=Shipping to')
    page.goto(url + 'phone')
    page.type('#phone', '5551234567')
    page.click('text=Save phone')
    page.wait_for_selector('#result:not(:empty)')
    page.goto(url + 'feed')
    for _ in range(12):
        page.mouse.wheel(0, 3000)
        page.wait_for_timeout(150)
    page.goto(url + 'modal')
    page.click('text=Edit profile')
    page.fill('#name', 'Ada Lovelace')
    page.click('#save')
    page.wait_for_selector('#result:not(:empty)')
    page.goto(url + 'settings')
    page.check('#weekly')
    page.click('text=Save settings')
    page.wait_for_selector('text=Settings saved')
    page.goto(url + 'toast')
    page.fill('#email', 'friend@example.com')
    page.click('text=Send invite')
    toast = page.wait_for_selector('#toast:not([hidden])').text_content()
    page.goto(url + 'signup')
    page.fill('input[name=email]', 'person@widgets.test')
    page.fill('input[name=password]', 'Long-pass-1')
    page.click('text=Create account')
    code = re.search(r'\b(\d{6})\b', email.message_from_bytes(sorted(mail_dir.glob('*.eml'))[-1].read_bytes()).get_payload()).group(1)
    page.fill('input[name=code]', code)
    page.click('button:has-text("Confirm")')
    page.goto(url + 'signin-2fa')
    page.fill('input[name=email]', DEMO[0])
    page.fill('input[name=password]', DEMO[1])
    page.click('button:has-text("Sign in")')
    page.fill('input[name=code]', totp(TOTP_SECRET))
    page.click('text=Verify')
    page.wait_for_selector('text=Signed in as')
    return {'download_size': size, 'toast': toast, 'body': page.content()}


@pytest.mark.slow
def test_a_person_can_use_every_widget_and_each_bug_shows(tmp_path):
    from playwright.sync_api import sync_playwright
    widgets = WidgetSite(tmp_path / 'mail')
    running = RunningWidgetSite(widgets)
    url = running.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            seen = _use_every_widget(browser.new_context(accept_downloads=True).new_page(), url, widgets.mail_dir)
            used = {e.removeprefix('used:') for e in widgets.events if e.startswith('used:')}
            assert used == {name for name, w in WIDGETS.items() if not w.gap}, set(WIDGETS) - used
            assert seen['download_size'] > 0 and seen['toast'].startswith('Invite sent')
            # Planted, the bugs show to the same person
            widgets.bugs = set(BUGS)
            page = browser.new_context(accept_downloads=True).new_page()
            page.goto(url + 'download')
            with page.expect_download() as download:
                page.click('text=Download the report')
            assert Path(download.value.path()).read_bytes() == b''
            page.goto(url + 'hover')
            page.hover('text=Menu (point at it)')  # one jump, no movement over it: the menu stays shut
            assert not page.locator('text=Reports').is_visible()
            page.goto(url + 'settings')
            assert page.evaluate('() => { const b = document.getElementById("save").getBoundingClientRect(); '
                                 'return document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2).id; }') == 'shield'
            page.goto(url + 'combo')
            page.type('#city', 'Pa')
            page.click('[role=option]:has-text("Paris")')
            page.click('text=Ship here')
            assert page.wait_for_selector('#result:not(:empty)').text_content().strip() == 'Shipping to'
            page.goto(url + 'reorder')
            page.drag_and_drop('text=Write the report', 'text=Book the room')
            page.click('text=Save order')
            page.wait_for_selector('text=Saved order')
            page.reload()
            assert page.locator('li[draggable]').first.text_content() == widgets.order[0]
            browser.close()
    finally:
        running.stop()
