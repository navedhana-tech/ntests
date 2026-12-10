"""
A bench site for the specialists: a small shop, clean by default, with faults to plant, each one a specialist should find. With
none planted, every specialist must find nothing: anything found then is a false alarm.

Accessibility: a field with no label, text too faint to read, a focus that can't be seen. Speed: a largest paint after 4 s,
a banner that shifts the page. Looks: the buy button recoloured, the plan card moved. Security: no Content-Security-Policy,
a session cookie readable by scripts, a key in the shipped script, a stack trace on a bad request, a staff record any signed-in
user can read (IDOR), a search that echoes what it is given as markup.

Every page shows the current time, which a visual reviewer must mask, and the server's answers set the usual security headers.
"""

from __future__ import annotations

import html
import http.server
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse


@dataclass
class Planted:
    name: str
    specialist: str  # accessibility, speed, visual or security
    page: str  # where it shows, by page type, as the specialist reports it
    rules: tuple[str, ...]  # the rule ids that catch it: any of them
    active: bool = False  # only an active probe finds it


FAULTS: dict[str, Planted] = {p.name: p for p in [
    Planted('missing_label', 'accessibility', '/signup', ('label',)),
    Planted('low_contrast', 'accessibility', '/about', ('color-contrast',)),
    Planted('focus_hidden', 'accessibility', '/team', ('focus-visible',)),
    Planted('slow_lcp', 'speed', '/products', ('lcp',)),
    Planted('layout_shift', 'speed', '/news', ('cls',)),
    Planted('button_recolored', 'visual', '/pricing', ('looks-changed',)),
    Planted('element_moved', 'visual', '/plans', ('looks-changed',)),
    Planted('no_csp', 'security', '/', ('header/content-security-policy',)),
    Planted('insecure_cookie', 'security', '/', ('cookie/httponly', 'cookie/samesite')),  # set with neither flag
    Planted('secret_in_js', 'security', '/', ('secret-in-page',)),
    Planted('verbose_error', 'security', '/report', ('verbose-error',)),
    Planted('idor', 'security', '/api/staff/{id}', ('idor',), active=True),
    Planted('reflected_marker', 'security', '/search', ('reflected-input',), active=True),
]}
USERS = {'alice@shop.test': ('Alice-pass-1', 1), 'bob@shop.test': ('Bob-pass-2', 2)}
STAFF = {1: {'id': 1, 'name': 'Alice', 'salary': 52000, 'owner': 'alice@shop.test'}, 2: {'id': 2, 'name': 'Bob', 'salary': 48000, 'owner': 'bob@shop.test'}}
PAGES = ('/', '/signup', '/about', '/team', '/products', '/news', '/pricing', '/plans', '/search', '/report')

STYLE = """body{font-family:sans-serif;margin:0;color:#1a1a1a;background:#fff}header,main,footer{padding:16px}nav a{margin-right:12px;color:#0645ad}
button{font-size:16px;padding:8px 16px;background:#0b5394;color:#fff;border:0;border-radius:4px}button:focus-visible,a:focus-visible,input:focus-visible{outline:3px solid #c60;outline-offset:2px}
.card{border:1px solid #888;padding:12px;width:220px;display:inline-block;vertical-align:top;margin:8px}.clock{color:#333}"""


_HERO: bytes = b''


def hero_picture() -> bytes:
    """A photo-like picture: browsers leave flat, low-detail images out of the largest paint, so a plain colour wouldn't count."""
    global _HERO
    if not _HERO:
        import io
        import random

        from PIL import Image

        rng = random.Random(7)
        picture = Image.frombytes('RGB', (900, 420), bytes(rng.randrange(256) for _ in range(900 * 420 * 3)))
        out = io.BytesIO()
        picture.save(out, 'PNG')
        _HERO = out.getvalue()
    return _HERO


class SpecialistSite:
    def __init__(self, faults: set[str] | None = None):
        self.faults = set(faults or ())
        unknown = self.faults - set(FAULTS)
        if unknown:
            raise ValueError(f'no fault {", ".join(sorted(unknown))}')
        self.sessions: dict[str, str] = {}
        self.probes: list[str] = []  # the active probes the site was sent, by path: a passive run must send none
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                site._answer(self, 'GET')

            def do_POST(self) -> None:
                site._answer(self, 'POST')

        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}/'

    def start(self) -> str:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self.url

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def plant(self, *names: str) -> None:
        self.faults |= set(names)

    # ------------------------------------------------------------------------------------------------------------ the pages

    def _page(self, title: str, body: str, script: str = '') -> str:
        clock = time.strftime('%H:%M:%S')
        nav = ''.join(f'<a href="{p}">{p.strip("/").capitalize() or "Home"}</a>' for p in PAGES[:9])
        return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)} - Shop</title><style>{STYLE}</style>'
                f'<script src="/app.js" defer></script></head><body><header><nav aria-label="Main">{nav}</nav></header>'
                f'<main><h1>{html.escape(title)}</h1>{body}</main><footer><p class="clock">Updated at <time>{clock}</time></p></footer>{script}</body></html>')

    def _body(self, path: str, query: dict[str, list[str]]) -> str | None:
        f = self.faults
        if path == '/':
            return self._page('Home', '<p>Tools and lessons for woodworkers.</p><p><a href="/products">See the products</a></p>')
        if path == '/signup':
            email = ('<input id="email" name="email" type="email" placeholder="you@example.com">' if 'missing_label' in f
                     else '<label for="email">Email</label> <input id="email" name="email" type="email">')
            return self._page('Sign up', f'<form method="post" action="/signup">{email}<br><label for="pw">Password</label> '
                                         '<input id="pw" name="password" type="password"><br><button type="submit">Create account</button></form>')
        if path == '/about':
            faint = ' style="color:#b8b8b8"' if 'low_contrast' in f else ''
            return self._page('About us', f'<p{faint}>We have made hand tools since 1984, in a small workshop by the river.</p>')
        if path == '/team':
            hide = '<style>.team button:focus,.team button:focus-visible{outline:none;box-shadow:none}</style>' if 'focus_hidden' in f else ''
            return self._page('Team', f'{hide}<div class="team"><button type="button">Meet Ana</button> <button type="button">Meet Ben</button></div>')
        if path == '/products':
            delay = 4500 if 'slow_lcp' in f else 0
            return self._page('Products', f'<img src="/hero.png?delay={delay}" alt="A workbench with planes and chisels" width="900" height="420">'
                                          '<p>Planes, chisels and saws.</p>')
        if path == '/news':
            script = ('<script>setTimeout(()=>{const b=document.createElement("div");b.style.cssText="height:480px;background:#eef";'
                      'b.textContent="Winter sale";document.querySelector("main").prepend(b);},600)</script>') if 'layout_shift' in f else ''
            items = ''.join(f'<p>News item {n}: the workshop is open on Saturdays this month.</p>' for n in range(1, 9))
            return self._page('News', items, script)
        if path == '/pricing':
            colour = ' style="background:#b00020"' if 'button_recolored' in f else ''
            return self._page('Pricing', f'<p>One plan, all tools.</p><button type="button"{colour}>Buy now</button>')
        if path == '/plans':
            shift = ' style="margin-left:420px"' if 'element_moved' in f else ''
            return self._page('Plans', f'<div class="card"{shift}><h2>Basic</h2><p>5 lessons</p></div><div class="card"><h2>Pro</h2><p>20 lessons</p></div>')
        if path == '/search':
            q = (query.get('q') or [''])[0]
            if q:
                self.probes.append(path)
            shown = q if 'reflected_marker' in f else html.escape(q)
            return self._page('Search', f'<form action="/search"><label for="q">Search</label> <input id="q" name="q"><button type="submit">Search</button></form>'
                                        + (f'<p>Results for {shown}</p>' if q else ''))
        if path == '/report':
            return self._page('Report', '<p>Monthly report.</p><p><a href="/report?month=13">Month 13</a></p>') if 'month' not in query else None
        return None

    # ------------------------------------------------------------------------------------------------------------ answering

    def _headers(self) -> dict[str, str]:
        headers = {'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'strict-origin-when-cross-origin', 'X-Frame-Options': 'DENY'}
        if 'no_csp' not in self.faults:
            headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
        return headers

    def _answer(self, h: http.server.BaseHTTPRequestHandler, method: str) -> None:
        url = urlparse(h.path)
        path, query = url.path, parse_qs(url.query)
        user = self.sessions.get(self._cookie(h, 'session') or (h.headers.get('Authorization') or '').removeprefix('Bearer ').strip())
        if path == '/app.js':
            key = "const MAPS_KEY = 'AKIA" + 'Q3EGZ7XKJ2LMN4PB' + "';\n" if 'secret_in_js' in self.faults else ''
            return self._send(h, 200, 'application/javascript', (key + 'document.documentElement.dataset.ready = "1";').encode())
        if path == '/hero.png':
            time.sleep(int((query.get('delay') or ['0'])[0]) / 1000)
            return self._send(h, 200, 'image/png', hero_picture())
        if path == '/api/login' and method == 'POST':
            body = json.loads(h.rfile.read(int(h.headers.get('Content-Length') or 0)) or b'{}')
            known = USERS.get(str(body.get('email')))
            if not known or known[0] != body.get('password'):
                return self._send(h, 401, 'application/json', b'{"error": "wrong email or password"}')
            token = secrets.token_hex(12)
            self.sessions[token] = str(body['email'])
            return self._send(h, 200, 'application/json', json.dumps({'token': token, 'staff_id': known[1]}).encode(), self._session_cookie(token))
        if path.startswith('/api/staff/'):
            if not user:
                return self._send(h, 401, 'application/json', b'{"error": "sign in"}')
            record = STAFF.get(int(path.rsplit('/', 1)[1]) if path.rsplit('/', 1)[1].isdigit() else -1)
            if record is None:
                return self._send(h, 404, 'application/json', b'{"error": "no such staff member"}')
            if record['owner'] != user:
                self.probes.append('/api/staff/{id}')
                if 'idor' not in self.faults:
                    return self._send(h, 403, 'application/json', b'{"error": "not yours"}')
            return self._send(h, 200, 'application/json', json.dumps({k: v for k, v in record.items() if k != 'owner'}).encode())
        if path == '/report' and 'month' in query:
            if 'verbose_error' in self.faults:
                trace = ('Traceback (most recent call last):\n  File "/srv/shop/reports.py", line 41, in monthly\n    start = date(year, month, 1)\n'
                         'ValueError: month must be in 1..12')
                return self._send(h, 500, 'text/html', self._page('Error', f'<pre>{html.escape(trace)}</pre>').encode())
            return self._send(h, 400, 'text/html', self._page('Report', '<p>There is no such month.</p>').encode())
        body = self._body(path, query)
        if body is None:
            return self._send(h, 404, 'text/html', self._page('Not found', '<p>There is no such page.</p>').encode())
        cookie = None if self._cookie(h, 'sid') else self._prefs_cookie()
        return self._send(h, 200, 'text/html', body.encode(), cookie)

    def _session_cookie(self, token: str) -> str:
        return f'session={token}; Path=/' + ('' if 'insecure_cookie' in self.faults else '; HttpOnly; SameSite=Lax')

    def _prefs_cookie(self) -> str:
        # Every visitor gets a session-like id, as most sites do: it must be HttpOnly unless the fault is planted
        return f'sid={secrets.token_hex(8)}; Path=/' + ('' if 'insecure_cookie' in self.faults else '; HttpOnly; SameSite=Lax')

    @staticmethod
    def _cookie(h: http.server.BaseHTTPRequestHandler, name: str) -> str | None:
        for part in (h.headers.get('Cookie') or '').split(';'):
            key, _, value = part.strip().partition('=')
            if key == name:
                return value
        return None

    def _send(self, h: http.server.BaseHTTPRequestHandler, status: int, kind: str, body: bytes, cookie: str | None = None) -> None:
        h.send_response(status)
        h.send_header('Content-Type', f'{kind}; charset=utf-8' if kind.startswith(('text', 'application/j')) else kind)
        h.send_header('Content-Length', str(len(body)))
        for key, value in self._headers().items():
            h.send_header(key, value)
        if cookie:
            h.send_header('Set-Cookie', cookie)
        h.end_headers()
        h.wfile.write(body)
