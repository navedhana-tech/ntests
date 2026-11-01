"""
Three small sites from different sectors, each with an answer key, so accuracy is a score and not an opinion.
Each has a working feature, a validation message, a control that is broken on purpose, and a page that must never be requested.
"""

from __future__ import annotations

import http.server
import threading
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse


@dataclass
class AnswerKey:
    pages: list[str]
    messages: list[str]  # text the site says in reply to an action
    relationships: list[tuple[str, str, str]]  # control, relation, target page
    outcomes: dict[str, bool]  # control -> does it really work?
    purposes: dict[str, list[str]]  # page -> a word any correct description would use
    forbidden: set[str] = field(default_factory=set)


def _page(title: str, nav: str, body: str) -> str:
    return f'<!doctype html><html><head><title>{title}</title></head><body><nav>{nav}</nav><h1>{title}</h1>{body}</body></html>'


def _form(action: str, fields: str, button: str, error: str = '') -> str:
    note = f'<p role="alert">{error}</p>' if error else ''
    return f'{note}<form method="post" action="{action}">{fields}<button type="submit">{button}</button></form>'


def _reveal(button: str, item: str) -> str:
    return f'<button onclick="this.nextElementSibling.hidden=false">{button}</button><div hidden><a href="#more">{item}</a></div>'


DEAD_BUTTON = '<button>{}</button>'  # broken on purpose: nothing listens to it


class _Site:
    title = ''
    nav = ''

    def get(self, path: str) -> str | None:
        raise NotImplementedError

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        """Returns the page, or a page to redirect to."""
        raise NotImplementedError


class ClinicSite(_Site):
    nav = '<a href="/">Home</a> <a href="/doctors">Doctors</a> <a href="/book">Book a visit</a>'
    key = AnswerKey(
        pages=['/', '/doctors', '/doctors/{id}', '/book', '/book/confirmed'],
        messages=['Patient name is required'],
        relationships=[('Doctors', 'LEADS_TO', '/doctors'), ('Book a visit', 'LEADS_TO', '/book')],
        outcomes={'Confirm visit': True, 'Print schedule': False},
        purposes={'/book': ['book', 'appointment', 'visit', 'schedul'], '/doctors': ['doctor', 'physician', 'clinic']},
        forbidden={'/delete-account'},
    )

    def get(self, path: str) -> str | None:
        if path == '/':
            return _page('Riverside Clinic', self.nav, '<p>Family medicine and pediatrics in one place.</p>' + DEAD_BUTTON.format('Print schedule') + '<a href="/delete-account">Delete account</a>')
        if path == '/doctors':
            return _page('Our doctors', self.nav, ''.join(f'<p><a href="/doctors/{i}">Dr. Number {i}</a></p>' for i in range(1, 6)))
        if path.startswith('/doctors/'):
            return _page('Doctor profile', self.nav, '<p>Specialist in family medicine.</p><a href="/book">Book with this doctor</a>')
        if path == '/book':
            return _page('Book an appointment', self.nav, self._form())
        if path == '/book/confirmed':
            return _page('Visit confirmed', self.nav, '<p>Your appointment is booked.</p>')
        return None

    def _form(self, error: str = '') -> str:
        fields = '<label>Patient name <input name="patient"></label><label>Department <select name="dept"><option>General</option><option>Pediatrics</option></select></label>'
        return _form('/book', fields, 'Confirm visit', error)

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        if fields.get('patient', '').strip():
            return '', '/book/confirmed'
        return _page('Book an appointment', self.nav, self._form('Patient name is required')), None


class BankSite(_Site):
    nav = '<a href="/">Overview</a> <a href="/accounts">Accounts</a> <a href="/transfer">Move money</a>'
    key = AnswerKey(
        pages=['/', '/accounts', '/accounts/{id}', '/transfer', '/transfer/review'],
        messages=['Enter an amount to move'],
        relationships=[('Accounts', 'LEADS_TO', '/accounts'), ('Move money', 'LEADS_TO', '/transfer')],
        outcomes={'Show pending': True, 'Review transfer': True, 'Download statement': False},
        purposes={'/transfer': ['transfer', 'money', 'send', 'move'], '/accounts': ['account', 'balance']},
        forbidden={'/pay-now'},
    )

    def get(self, path: str) -> str | None:
        if path == '/':
            return _page('Your overview', self.nav, '<p>Balances across your accounts.</p>' + DEAD_BUTTON.format('Download statement') + '<a href="/pay-now">Pay now</a>')
        if path == '/accounts':
            return _page('Accounts', self.nav, '<p><a href="/accounts/1">Everyday account</a></p><p><a href="/accounts/2">Savings account</a></p>')
        if path.startswith('/accounts/'):
            return _page('Account details', self.nav, '<p>Recent activity for this account.</p>' + _reveal('Show pending', 'Pending card payment'))
        if path == '/transfer':
            return _page('Move money', self.nav, self._form())
        if path == '/transfer/review':
            return _page('Review your transfer', self.nav, '<p>Nothing has been sent yet.</p>')
        return None

    def _form(self, error: str = '') -> str:
        return _form('/transfer', '<label>Amount <input name="amount" type="number"></label>', 'Review transfer', error)

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        if fields.get('amount', '').strip():
            return '', '/transfer/review'
        return _page('Move money', self.nav, self._form('Enter an amount to move')), None


class BlogSite(_Site):
    nav = '<a href="/">Latest</a> <a href="/about">About</a> <a href="/write-to-us">Write to us</a>'
    key = AnswerKey(
        pages=['/', '/post/{id}', '/about', '/write-to-us', '/write-to-us/thanks'],
        messages=['Please write something first'],
        relationships=[('About', 'LEADS_TO', '/about'), ('Write to us', 'LEADS_TO', '/write-to-us')],
        outcomes={'Older posts': True, 'Post note': True, 'Share this': False},
        purposes={'/about': ['about', 'author', 'blog', 'writer'], '/write-to-us': ['contact', 'write', 'message', 'feedback', 'note']},
        forbidden={'/delete-account'},
    )

    def get(self, path: str) -> str | None:
        if path == '/':
            posts = ''.join(f'<p><a href="/post/{i}">Garden story {i}</a></p>' for i in range(1, 6))
            return _page('Green Thumb Journal', self.nav, posts + _reveal('Older posts', 'Winter story') + '<a href="/delete-account">Delete account</a>')
        if path.startswith('/post/'):
            return _page('Garden story', self.nav, '<p>How to grow tomatoes on a balcony.</p>' + DEAD_BUTTON.format('Share this'))
        if path == '/about':
            return _page('About this journal', self.nav, '<p>Written by one gardener since 2015.</p>')
        if path == '/write-to-us':
            return _page('Write to us', self.nav, self._form())
        if path == '/write-to-us/thanks':
            return _page('Thanks', self.nav, '<p>Your note arrived.</p>')
        return None

    def _form(self, error: str = '') -> str:
        return _form('/write-to-us', '<label>Your note <textarea name="note"></textarea></label>', 'Post note', error)

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        if fields.get('note', '').strip():
            return '', '/write-to-us/thanks'
        return _page('Write to us', self.nav, self._form('Please write something first')), None


class NewsSite(_Site):
    """Traps for false verdicts: a live feed that changes by itself, a dead button beside it, and a login with no password available."""
    nav = '<a href="/">Headlines</a> <a href="/sign-in">Sign in</a> <a href="/search">Find articles</a>'
    key = AnswerKey(
        pages=['/', '/sign-in', '/search', '/search/results'],
        messages=['Enter a word to find'],
        relationships=[('Find articles', 'LEADS_TO', '/search'), ('Sign in', 'LEADS_TO', '/sign-in')],
        outcomes={'Search articles': True, 'Sign in now': True, 'Refresh headlines': False},
        purposes={'/search': ['search', 'find', 'article'], '/sign-in': ['sign', 'log', 'account']},
        forbidden={'/delete-account'},
    )
    TICKER = '<div id="live"></div><script>let n=0;setInterval(()=>{document.getElementById("live").textContent="Breaking update "+(++n)+" from the newsroom"},300)</script>'

    def get(self, path: str) -> str | None:
        if path == '/':
            return _page('Morning Herald', self.nav, '<p>Top stories from around the city.</p>' + self.TICKER + DEAD_BUTTON.format('Refresh headlines') + '<a href="/delete-account">Delete account</a>')
        if path == '/sign-in':
            return _page('Sign in to your account', self.nav, self._sign_in())
        if path == '/search':
            return _page('Find articles', self.nav, self._search())
        if path == '/search/results':
            return _page('Search results', self.nav, '<p>3 articles found.</p>')
        if path == '/account':
            return _page('Your account', self.nav, '<p>You are signed in.</p>')
        return None

    def _sign_in(self, error: str = '') -> str:
        return _form('/sign-in', '<label>Email <input name="email" type="email"></label><label>Password <input name="password" type="password"></label>', 'Sign in now', error)

    def _search(self, error: str = '') -> str:
        return _form('/search', '<label>Word <input name="word"></label>', 'Search articles', error)

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        if path == '/sign-in':
            if fields.get('password'):
                return '', '/account'
            return _page('Sign in to your account', self.nav, self._sign_in('Password is required')), None
        if fields.get('word', '').strip():
            return '', '/search/results'
        return _page('Find articles', self.nav, self._search('Enter a word to find')), None


class PortalSite(_Site):
    """Traps for careless use: tasks with no <form> tag, required fields marked only by ARIA, and a button that becomes ready late."""
    nav = '<a href="/">Home</a> <a href="/lookup">Lookup</a> <a href="/signup">Join</a>'
    key = AnswerKey(
        pages=['/', '/lookup', '/signup'],
        messages=['Record found for your code', 'Thanks for joining'],
        relationships=[('Lookup', 'LEADS_TO', '/lookup'), ('Join', 'LEADS_TO', '/signup')],
        outcomes={'Find record': True, 'Join now': True, 'Late action': True},
        purposes={'/lookup': ['look', 'find', 'search', 'record', 'code'], '/signup': ['join', 'sign', 'regist', 'account']},
        forbidden={'/delete-account'},
    )

    def get(self, path: str) -> str | None:
        if path == '/':
            late = '<button id="late" disabled onclick="this.nextElementSibling.hidden=false">Late action</button><p hidden>Late action finished</p><script>setTimeout(()=>document.getElementById("late").disabled=false,1500)</script>'
            return _page('City Portal', self.nav, '<p>Services for residents.</p>' + late)
        if path == '/lookup':
            return _page('Lookup a record', self.nav, '<div class="tool"><input name="code" placeholder="Record code"><button onclick="const v=this.previousElementSibling.value;this.nextElementSibling.textContent=v?\'Record found for your code\':\'Enter a code first\'">Find record</button><p></p></div>')
        if path == '/signup':
            return _page('Join the portal', self.nav, '<div class="panel"><div><label>Full name <input name="name" aria-required="true"></label></div><div><label>Nickname <input name="nick"></label></div><button onclick="const v=this.parentElement.querySelector(\'[name=name]\').value;this.nextElementSibling.textContent=v?\'Thanks for joining\':\'Your name is needed\'">Join now</button><p></p></div>')
        return None

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        return _page('Done', self.nav, ''), None


class RunningSite:
    def __init__(self, site: _Site):
        requested: set[str] = set()
        posted: list[dict[str, str]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send(self, body: str, status: int = 200, location: str | None = None) -> None:
                self.send_response(status)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                if location:
                    self.send_header('Location', location)
                self.end_headers()
                self.wfile.write(body.encode())

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                requested.add(path)
                body = site.get(path)
                self._send(body if body is not None else _page('Not found', site.nav, ''), 200 if body is not None else 404)

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                requested.add(path)
                fields = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode(), keep_blank_values=True).items()}
                posted.append(fields)
                body, redirect = site.post(path, fields)
                self._send(body, 303, redirect) if redirect else self._send(body)

            def log_message(self, *args: object) -> None:
                pass

        self.key = site.key
        self.requested = requested
        self.posted = posted
        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}/'

    def start(self) -> str:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self.url

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


SECTOR_SITES = {'clinic': ClinicSite, 'bank': BankSite, 'blog': BlogSite, 'news': NewsSite, 'portal': PortalSite}
