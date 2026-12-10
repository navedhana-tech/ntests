"""
The security reviewer. Passive by default: it reads what each screen already shows a visitor, and sends nothing a visitor
wouldn't. Its headers (Content-Security-Policy, frame protection, X-Content-Type-Options, Referrer-Policy, and HSTS on https),
its cookies (one that holds a session must be HttpOnly, Secure on https, and have SameSite), what an https page loads over
http, keys and tokens in its markup and scripts, stack traces and database errors in it or in the answers of its links, and a
directory listing.

Active probes run only on a test environment the client owns, when the person ticked "allow security probes", and only on the
project's own host, never a third party's: a record of one test account read with the other's session (IDOR), a harmless
marker sent in each query field to see whether it comes back as markup (reflected input), and a quote to see whether a
database error comes back. Nothing is written: reads only.

A confirmed high finding stops the release; the rest are risks.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from qa_agents.specialists.base import Fault

KIND = 'security'
HEADERS = {  # header: (rule, severity, what is missing)
    'content-security-policy': ('header/content-security-policy', 'medium', 'No Content-Security-Policy'),
    'x-content-type-options': ('header/x-content-type-options', 'low', 'No X-Content-Type-Options: nosniff'),
    'referrer-policy': ('header/referrer-policy', 'low', 'No Referrer-Policy'),
}
SECRETS = {  # what a key looks like: specific shapes only, so a random id is never taken for one
    'AWS access key': r'\b(AKIA|ASIA)[0-9A-Z]{16}\b',
    'Google API key': r'\bAIza[0-9A-Za-z_\-]{35}\b',
    'GitHub token': r'\bgh[pousr]_[A-Za-z0-9]{36}\b',
    'Slack token': r'\bxox[baprs]-[A-Za-z0-9\-]{10,}\b',
    'Stripe secret key': r'\b(sk|rk)_live_[A-Za-z0-9]{20,}\b',
    'private key': r'-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----',
}
ERRORS = {  # a stack trace or a database error shown to a visitor
    'Python traceback': r'Traceback \(most recent call last\)',
    'Java stack trace': r'\bat [a-z]+(\.[a-zA-Z_$][\w$]*){2,}\([\w$]+\.java:\d+\)',
    '.NET stack trace': r'\bat [\w.]+\(.*\) in [^\n]+:line \d+',
    'PHP error': r'(Fatal error|Warning|Parse error): .{0,200} on line \d+',
    'Node stack trace': r'\n\s+at .+ \((/|[A-Z]:\\).+:\d+:\d+\)',
    'SQL error': r"SQLSTATE\[|ORA-\d{5}|You have an error in your SQL syntax|unterminated quoted string|SQLite3?::|psycopg2\.\w*Error|syntax error at or near",
}
SQL_ERROR = re.compile(ERRORS['SQL error'], re.IGNORECASE)
SESSION_NAME = re.compile(r'sess|sid\b|^sid|token|auth|jwt|login|remember', re.IGNORECASE)
SITE_WIDE = ('header/', 'cookie/', 'secret-in-page')
CHECKED = [*(r for r, _s, _w in HEADERS.values()), 'header/frame-protection', 'header/strict-transport-security', 'cookie/httponly', 'cookie/secure',
           'cookie/samesite', 'mixed-content', 'secret-in-page', 'verbose-error', 'directory-listing']
PROBES = ['idor', 'reflected-input', 'sql-error']
MARKER = 'ntq7x'  # sent as <i>ntq7x</i>: harmless markup that only comes back unescaped where input is echoed as markup


def judge(page: str, surface: dict[str, Any]) -> list[Fault]:
    """Faults from what a screen shows passively (the driver's security_surface)."""
    faults: list[Fault] = []
    add = lambda rule, severity, title, evidence: faults.append(Fault(KIND, rule, severity, page, title, evidence[:300], 'OWASP'))
    headers = {k.lower(): v for k, v in (surface.get('headers') or {}).items()}
    if headers:
        for name, (rule, severity, title) in HEADERS.items():
            if not headers.get(name):
                add(rule, severity, title, f'The answer for {page} has no {name} header')
        if 'x-frame-options' not in headers and 'frame-ancestors' not in headers.get('content-security-policy', ''):
            add('header/frame-protection', 'medium', 'Can be framed by another site (clickjacking)', f'{page}: no X-Frame-Options and no CSP frame-ancestors')
        if surface.get('https') and 'strict-transport-security' not in headers:
            add('header/strict-transport-security', 'medium', 'No Strict-Transport-Security on https', f'{page}: no HSTS header')
    for c in surface.get('cookies') or []:
        if not SESSION_NAME.search(str(c.get('name') or '')):
            continue
        if not c.get('httpOnly'):
            add('cookie/httponly', 'medium', 'A session cookie is readable by scripts', f"Cookie {c['name']} has no HttpOnly flag")
        if surface.get('https') and not c.get('secure'):
            add('cookie/secure', 'medium', 'A session cookie can travel over http', f"Cookie {c['name']} has no Secure flag")
        if not c.get('sameSite'):
            add('cookie/samesite', 'low', 'A session cookie has no SameSite', f"Cookie {c['name']} has no SameSite attribute")
    if surface.get('insecure'):
        add('mixed-content', 'medium', 'An https page loads parts over http', ', '.join(surface['insecure'][:3]))
    for where, text in [(page, surface.get('html') or ''), *((s.get('url', ''), s.get('text') or '') for s in surface.get('scripts') or [])]:
        for what, pattern in SECRETS.items():
            if m := re.search(pattern, text):
                add('secret-in-page', 'high', f'A {what} is shipped to every visitor', f'{what} in {where}: {m.group(0)[:8]}...')
                break
    for answer in [{'url': page, 'status': surface.get('status'), 'text': surface.get('text') or ''}, *(surface.get('link_answers') or [])]:
        for what, pattern in ERRORS.items():
            if re.search(pattern, answer.get('text') or '', re.IGNORECASE if what == 'SQL error' else 0):
                add('verbose-error', 'medium', 'A stack trace or database error is shown to visitors', f"{what} in the answer of {answer.get('url')} ({answer.get('status')})")
                break
        else:
            continue
        break
    if re.search(r'<title>\s*Index of /', surface.get('html') or '', re.IGNORECASE):
        add('directory-listing', 'medium', 'A folder lists its files', f'{page} is a directory listing')
    return faults


def site_wide(faults: list[Fault]) -> list[Fault]:
    """A header, cookie or key that every page shares is one fault, on the first screen it was seen on."""
    kept, seen = [], set()
    for f in faults:
        if f.rule.startswith(SITE_WIDE):
            if f.rule in seen:
                continue
            seen.add(f.rule)
        kept.append(f)
    return kept


async def look(driver, page: str, fields: set[tuple[str, str]] | None = None) -> tuple[list[Fault], str]:
    """One passive look; the address fields it saw are added to `fields`, for the probes if they are allowed."""
    surface = await driver.security_surface()
    if not surface:
        return [], 'none'
    if fields is not None:
        fields.update((str(u), str(n)) for u, n in surface.get('query_fields') or [])
    return judge(page, surface), 'passive'


# ------------------------------------------------------------------------------------------------- active probes, opt-in only

def same_host(url: str, base: str) -> bool:
    a, b = urlsplit(url), urlsplit(base)
    return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)


def with_param(url: str, name: str, value: str) -> str:
    parts = urlsplit(url)
    query = [(k, value if k == name else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    if name not in dict(query):
        query.append((name, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))


def own_ids(answer: Any) -> set[str]:
    """The ids an account's sign-in answer names as its own: fields called id or ending in _id, at the top level."""
    if not isinstance(answer, dict):
        return set()
    return {str(v) for k, v in answer.items() if (k == 'id' or k.endswith('_id') or k.endswith('Id')) and isinstance(v, (int, str)) and str(v).strip()}


async def probe(base: str, query_fields: list[tuple[str, str]], records: list[str], accounts: list[dict[str, Any]]) -> tuple[list[Fault], list[str]]:
    """The active probes, on `base`'s host only. `query_fields`: (page address, field name) of GET fields seen on the screens.
    `records`: address templates with {id}, like /api/staff/{id}. `accounts`: two test accounts, each {sign_in, body} for a
    JSON sign-in that answers a token or sets a cookie, or {headers}. Returns the faults and what could not be probed."""
    import httpx

    faults, gaps = [], []
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        for page_url, field in query_fields:
            if not same_host(page_url, base):
                continue
            path = urlsplit(page_url).path or '/'
            try:
                marked, quoted = await client.get(with_param(page_url, field, f'"><i>{MARKER}</i>')), await client.get(with_param(page_url, field, "ntq'"))
            except httpx.HTTPError as e:
                gaps.append(f'{field} on {path}: not probed, the site did not answer ({e.__class__.__name__})')
                continue
            answer = marked
            if f'<i>{MARKER}</i>' in answer.text:
                faults.append(Fault(KIND, 'reflected-input', 'high', path, 'Input comes back as markup (reflected XSS)',
                                    f'{field} on {path}: the marker <i>{MARKER}</i> came back unescaped', 'OWASP A03 Injection'))
            if SQL_ERROR.search(quoted.text):
                faults.append(Fault(KIND, 'sql-error', 'high', path, 'A quote in input gives a database error (SQL injection)',
                                    f"{field} on {path}: a single quote made the answer show a database error ({quoted.status_code})", 'OWASP A03 Injection'))
        if records:
            try:
                sessions = [await _sign_in(client, base, a) for a in accounts[:2]] if len(accounts) >= 2 else []
            except httpx.HTTPError:
                sessions = []
            if len(sessions) < 2 or not all(sessions):
                gaps.append('IDOR: needs two test accounts that can sign in (security_accounts)')
            else:
                try:
                    faults += await _idor(client, base, records, sessions)
                except httpx.HTTPError as e:
                    gaps.append(f'IDOR: the site stopped answering ({e.__class__.__name__})')
    return faults, gaps


async def _sign_in(client, base: str, account: dict[str, Any]) -> dict[str, Any] | None:
    if account.get('headers'):
        return {'headers': dict(account['headers']), 'own': {str(i) for i in account.get('own_ids') or []}}
    url = urlsplit(base)._replace(path=urlsplit(account.get('sign_in', '')).path or '/').geturl()
    if not account.get('sign_in') or not same_host(url, base):
        return None
    answer = await client.post(url, json=account.get('body') or {})
    client.cookies.clear()  # each account's session goes only where it is given, never left in the shared jar
    if answer.status_code >= 400:
        return None
    data = answer.json() if 'json' in answer.headers.get('content-type', '') else {}
    token = data.get('token') or data.get('access_token') if isinstance(data, dict) else None
    headers = {'Authorization': f'Bearer {token}'} if token else {'Cookie': '; '.join(f'{k}={v}' for k, v in answer.cookies.items())}
    return {'headers': headers, 'own': own_ids(data) | {str(i) for i in account.get('own_ids') or []}}


async def _idor(client, base: str, records: list[str], sessions: list[dict[str, Any]]) -> list[Fault]:
    """Each account's own record read with the other's session: an answer of 200 with the same record is someone else's data."""
    faults = []
    for template in records:
        for owner, other in ((sessions[0], sessions[1]), (sessions[1], sessions[0])):
            for record in sorted(owner['own'] - other['own']):
                url = urlsplit(base)._replace(path=template.replace('{id}', record)).geturl()
                mine = await client.get(url, headers=owner['headers'])
                theirs = await client.get(url, headers=other['headers'])
                if mine.status_code == 200 and theirs.status_code == 200 and theirs.content == mine.content:
                    faults.append(Fault(KIND, 'idor', 'high', template, "Another account's record can be read (IDOR)",
                                        f'{template.replace("{id}", record)}: the owner and another signed-in account both get it (200)', 'OWASP A01 Broken access control'))
                    break
            if faults and faults[-1].page == template:
                break
    return faults
