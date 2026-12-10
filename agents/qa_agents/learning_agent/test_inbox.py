"""
Test data a person gets from outside the site: the confirmation code or magic link a sign-up mails, and the code of an
authenticator app. The mail comes from a test inbox the client owns (IMAP), or from a local mail sink in a dev setup, a folder of
.eml files as a fake SMTP server keeps them. The authenticator's codes come from the project's TOTP secret, by the standard
algorithm (RFC 6238). Both are given by the app as environment variables, from the project's settings and the OS keychain:

    NTESTS_MAIL_SINK                                  a folder of .eml files
    NTESTS_IMAP_HOST, NTESTS_IMAP_USER, NTESTS_IMAP_PASSWORD, NTESTS_IMAP_PORT (993)
    NTESTS_TOTP_SECRET                                base32, as an authenticator's QR code holds it

Nothing read is kept: a code is typed and forgotten.
"""

from __future__ import annotations

import base64
import email
import email.policy
import hashlib
import hmac
import imaplib
import os
import re
import struct
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

CODE_WORDS = re.compile(r'\b(code|otp|one[- ]time|verification|verify|confirm|pin|token|2fa|two[- ]factor|authenticator|passcode)\b', re.I)
AUTHENTICATOR_WORDS = re.compile(r'\b(authenticator|two[- ]factor|2fa|totp|mfa|multi[- ]factor|security key app)\b', re.I)
MAIL_WAIT_SECONDS = 20
MAIL_FRESH_SECONDS = 30 * 60  # a code older than this has expired on most sites


def totp(secret: str, at: float | None = None, step: int = 30, digits: int = 6) -> str:
    """The code an authenticator app shows now for this secret."""
    key = base64.b32decode(secret.replace(' ', '').upper() + '=' * (-len(secret.replace(' ', '')) % 8))
    digest = hmac.new(key, struct.pack('>Q', int((time.time() if at is None else at) // step)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return str((struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def address_on(url: str, text: str = '') -> str:
    """The email a page says it sent a code to: in its address, like ?email=..., else in its words. '' when there is none."""
    from urllib.parse import unquote
    found = re.search(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+', unquote(url)) or re.search(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+', text)
    return found.group(0) if found else ''


def is_code_field(control: dict[str, Any], name: str = '') -> bool:
    """A field for a one-time code, by HTML's own autocomplete token or by its words."""
    attrs = control.get('attributes') or {}
    if str(attrs.get('autocomplete') or '').strip().lower() == 'one-time-code':
        return True
    if str(attrs.get('type') or '').lower() in ('email', 'password', 'hidden', 'file', 'checkbox', 'radio', 'submit', 'button'):
        return False
    # Something typed into: a button named "Confirm" or "Verify" is not where a code goes
    if str(control.get('tag_name') or '').lower() not in ('input', 'textarea', '') and str(control.get('role') or '').lower() not in ('textbox', 'spinbutton'):
        return False
    words = ' '.join(str(v) for v in (name, control.get('ax_name'), attrs.get('name'), attrs.get('id'), attrs.get('placeholder'), attrs.get('aria-label')) if v)
    return bool(CODE_WORDS.search(words)) and not re.search(r'\b(postal|zip|post|country|area|promo|coupon|discount|voucher)\b', words, re.I)


class Message(Protocol):
    to: str
    subject: str
    body: str
    at: float


class _Mail:
    def __init__(self, raw: bytes):
        message = email.message_from_bytes(raw, policy=email.policy.default)
        self.to = str(message.get('To') or '').lower()
        self.subject = str(message.get('Subject') or '')
        part = message.get_body(preferencelist=('plain', 'html'))
        self.body = part.get_content() if part is not None else ''
        try:
            self.at = parsedate_to_datetime(str(message.get('Date'))).timestamp()
        except (TypeError, ValueError):
            self.at = 0.0


class MailSink:
    """A folder of .eml files, as a dev setup's fake SMTP server keeps them."""

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)

    def messages(self, since: float) -> list[_Mail]:
        found = []
        for file in sorted(self.folder.glob('*.eml'), key=lambda f: f.stat().st_mtime, reverse=True)[:50]:
            mtime = file.stat().st_mtime
            if mtime < since:
                break
            mail = _Mail(file.read_bytes())
            mail.at = mail.at or mtime
            found.append(mail)
        return found


class ImapInbox:
    """A test inbox the client owns, read over IMAP with TLS. Only read: nothing is deleted or marked."""

    def __init__(self, host: str, user: str, password: str, port: int = 993, folder: str = 'INBOX'):
        self.host, self.user, self.password, self.port, self.folder = host, user, password, port, folder

    def messages(self, since: float) -> list[_Mail]:
        with imaplib.IMAP4_SSL(self.host, self.port, timeout=20) as box:
            box.login(self.user, self.password)
            box.select(self.folder, readonly=True)
            day = time.strftime('%d-%b-%Y', time.gmtime(since))
            _, found = box.search(None, 'SINCE', day)
            ids = (found[0] or b'').split()[-30:]
            mails = []
            for number in reversed(ids):
                _, data = box.fetch(number.decode(), '(BODY.PEEK[])')
                raw = next((part[1] for part in data if isinstance(part, tuple)), b'')
                mail = _Mail(raw)
                if mail.at >= since:
                    mails.append(mail)
            return mails


def inbox_from_env() -> MailSink | ImapInbox | None:
    if folder := os.environ.get('NTESTS_MAIL_SINK'):
        return MailSink(folder)
    host, user, password = (os.environ.get(f'NTESTS_IMAP_{k}') for k in ('HOST', 'USER', 'PASSWORD'))
    if host and user and password:
        return ImapInbox(host, user, password, int(os.environ.get('NTESTS_IMAP_PORT') or 993))
    return None


def totp_secret_from_env() -> str:
    return os.environ.get('NTESTS_TOTP_SECRET', '')


def code_in(mail: Any) -> str:
    """The one-time code in a mail: digits, or letters and digits, on a line that speaks of a code, else the first such token."""
    text = f'{mail.subject}\n{re.sub(r"<[^>]+>", " ", mail.body)}'
    tokens = lambda line: re.findall(r'\b(?=[A-Z0-9-]*\d)[A-Z0-9]{4,8}\b', line)
    # Right after a word for a code, as "your code is 482913" or "one-time code: A7K2Q9", before anything else on the line
    if after := re.search(r'\b(?:code|otp|passcode|pin|token)\b[^A-Za-z0-9\n]{0,4}(?:is\b[^A-Za-z0-9\n]{0,3})?((?=[A-Z0-9]*\d)[A-Z0-9]{4,8})\b', text, re.I):
        return after.group(1)
    lines = text.splitlines()
    for line in [t for t in lines if CODE_WORDS.search(t)] + lines:
        if found := tokens(line):
            return found[0]
    return ''


def link_in(mail: Any, host: str) -> str:
    """A link in a mail to the site itself, like a magic sign-in or confirmation link."""
    for link in re.findall(r'https?://[^\s"\'<>]+', mail.body):
        if urlsplit(link).hostname == host:
            return link.rstrip('.,);')
    return ''


class TestData:
    """Where a code or a link comes from for a field or a page; None of either when the project gave none."""

    __test__ = False  # not a pytest class

    def __init__(self, inbox: Any = None, totp_secret: str = ''):
        self.inbox, self.totp_secret = inbox, totp_secret
        self.started = time.time()

    @classmethod
    def from_env(cls) -> TestData:
        return cls(inbox_from_env(), totp_secret_from_env())

    def _wait_for(self, pick: Any, to: str, wait: float) -> str:
        deadline = time.time() + wait
        while True:
            try:
                mails = self.inbox.messages(max(self.started - MAIL_FRESH_SECONDS, time.time() - MAIL_FRESH_SECONDS))
            except Exception:
                mails = []  # an inbox that can't be read now gives nothing, as an empty one does
            for mail in mails:
                if (not to or to.lower() in mail.to) and (found := pick(mail)):
                    return found
            if time.time() >= deadline:
                return ''
            time.sleep(1)

    def code_for(self, page_text: str, field_words: str, to: str = '', wait: float = MAIL_WAIT_SECONDS) -> str:
        """The code a person would type: the authenticator's, when the page or the field speaks of one and a secret was given,
        else the newest one mailed to this address. '' when there is neither."""
        if self.totp_secret and (AUTHENTICATOR_WORDS.search(field_words) or AUTHENTICATOR_WORDS.search(page_text) or not self.inbox):
            return totp(self.totp_secret)
        return self._wait_for(code_in, to, wait) if self.inbox is not None else ''

    def link_for(self, host: str, to: str = '', wait: float = 5) -> str:
        return self._wait_for(lambda mail: link_in(mail, host), to, wait) if self.inbox is not None else ''
