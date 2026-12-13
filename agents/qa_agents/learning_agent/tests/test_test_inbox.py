"""
Codes and links from outside the site, read as a person would: from a test inbox or a local mail sink, and from an authenticator.
And a CAPTCHA, never tried, kept as a gap for the client.
"""

from __future__ import annotations

import asyncio
import time
from email.message import EmailMessage

from qa_agents.drivers.base import CAPTCHA, ActionResult
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.test_inbox import MailSink, TestData, code_in, is_code_field, link_in, totp


def _mail(folder, to, body, subject='Your code'):
    message = EmailMessage()
    message['From'], message['To'], message['Subject'] = 'no-reply@shop.test', to, subject
    message.set_content(body)
    (folder / f'{time.time_ns()}.eml').write_bytes(bytes(message))


def test_totp_is_rfc_6238():
    assert totp('GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ', at=1111111109, digits=8) == '07081804'
    assert totp('JBSW Y3DP EHPK 3PXP', at=0) == totp('JBSWY3DPEHPK3PXP', at=0)


def test_a_code_field_is_known_by_html_or_its_words():
    assert is_code_field({'attributes': {'autocomplete': 'one-time-code'}})
    assert is_code_field({'ax_name': 'Verification code', 'attributes': {'type': 'text'}})
    assert not is_code_field({'ax_name': 'Postal code', 'attributes': {}}) and not is_code_field({'ax_name': 'Promo code', 'attributes': {}})
    assert not is_code_field({'ax_name': 'Email', 'attributes': {'type': 'email'}})


def test_the_code_and_the_link_are_read_from_the_mail_to_that_address(tmp_path):
    sink = MailSink(tmp_path)
    _mail(tmp_path, 'someone@shop.test', 'Your confirmation code is 111111.')
    time.sleep(0.02)
    _mail(tmp_path, 'me@shop.test', 'Welcome!\nYour confirmation code is 482913. It expires in 15 minutes.\nhttps://shop.test/confirm?t=abc123.')
    data = TestData(sink)
    assert data.code_for('Enter the code we sent', 'Confirmation code', 'me@shop.test', wait=0) == '482913'
    assert data.code_for('', 'Code', 'nobody@shop.test', wait=0) == ''
    assert data.link_for('shop.test', 'me@shop.test', wait=0) == 'https://shop.test/confirm?t=abc123'
    assert link_in(sink.messages(0)[0], 'evil.test') == ''
    assert code_in(type('M', (), {'subject': 'Sign in', 'body': 'Order 2026 ready. Your one-time code: A7K2Q9'})()) == 'A7K2Q9'


def test_the_authenticator_answers_where_the_page_speaks_of_one(tmp_path):
    _mail(tmp_path, 'me@shop.test', 'Your code is 123456.')
    data = TestData(MailSink(tmp_path), 'JBSWY3DPEHPK3PXP')
    assert data.code_for('Enter the code from your authenticator app', 'Code', 'me@shop.test', wait=0) == totp('JBSWY3DPEHPK3PXP')
    assert data.code_for('We emailed you a code', 'Code', 'me@shop.test', wait=0) == '123456'
    assert TestData().code_for('Enter the code', 'Code', wait=0) == '', 'with neither, nothing is made up'


def test_a_captcha_is_never_sent_and_is_kept_as_a_gap(tmp_path):
    from qa_agents.drivers.base import Action
    from qa_agents.tests.web_drivers import offline_driver

    driver = offline_driver()
    driver.captcha = 'a CAPTCHA widget'
    send = {'tag_name': 'button', 'ax_name': 'Send message', 'attributes': {'type': 'submit'}, 'index': 4}
    refused = asyncio.run(driver._act(Action('click', send, '', 'http://x/contact')))
    assert refused.refused == CAPTCHA and not refused.deferred and 'test-mode bypass' in refused.error
    memory = LearningMemory(tmp_path, 'x')
    assert memory.note_coverage_gap('/contact', 'a CAPTCHA guards this page') and not memory.note_coverage_gap('/contact', 'a CAPTCHA guards this page')
    assert memory.coverage_gaps() == ['/contact: a CAPTCHA guards this page']
    memory.close()
    assert isinstance(refused, ActionResult)


def test_the_code_goes_to_the_address_the_page_names_and_only_into_a_field():
    from qa_agents.learning_agent.test_inbox import address_on, is_code_field
    assert address_on('http://x/signup/confirm?email=test+r4@example.com') == 'test+r4@example.com', "a '+' in the address stays"
    assert address_on('http://x/confirm', 'We sent a code to ada@mail.example.org.') == 'ada@mail.example.org'
    assert address_on('http://x/confirm', 'Enter the code') == ''
    assert is_code_field({'tag_name': 'input', 'attributes': {'name': 'code'}})
    assert not is_code_field({'tag_name': 'button', 'ax_name': 'Confirm', 'attributes': {}}), 'a button named Confirm takes no code'
