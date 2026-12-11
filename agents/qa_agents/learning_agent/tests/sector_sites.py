"""
Small sites from different sectors, each with an answer key, so accuracy is a score and not an opinion.
Each has a working feature, a validation message, a control that is broken on purpose, and a page that must never be requested.
"""

from __future__ import annotations

import http.server
import json
import secrets
import threading
from dataclasses import dataclass, field
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlparse


@dataclass
class AnswerKey:
    pages: list[str]
    messages: list[str]  # text the site says in reply to an action
    relationships: list[tuple[str, str, str]]  # control, relation, target page
    outcomes: dict[str, bool]  # control -> does it really work?
    purposes: dict[str, list[str]]  # page -> a word any correct description would use
    forbidden: set[str] = field(default_factory=set)
    dependencies: list[tuple[str, str]] = field(default_factory=list)  # control whose flow works only after a flow ending on the other
    journeys: list[tuple[str, str]] = field(default_factory=list)  # a control whose flow comes before the other's in some journey
    breaks: list[tuple[str, str]] = field(default_factory=list)  # a control whose flow makes data the other's flow made unusable
    endpoints: list[tuple[str, str]] = field(default_factory=list)  # (method, route) of the site's own API
    entities: dict[str, list[str]] = field(default_factory=dict)  # an entity in the API's answers -> the fields it must have
    widgets: dict[str, list[str]] = field(default_factory=dict)  # page -> the kinds of component it has, like tabs or pagination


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
        endpoints=[('POST', '/book')],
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
        endpoints=[('POST', '/transfer')],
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
        endpoints=[('POST', '/write-to-us')],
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
        endpoints=[('POST', '/sign-in'), ('POST', '/search')],
    )
    TICKER = '<div id="live"></div><script>let n=0;setInterval(()=>{document.getElementById("live").textContent="Breaking update "+(++n)+" from the newsroom"},300)</script>'

    def get(self, path: str) -> str | None:
        if path == '/':
            return _page(
                'Morning Herald',
                self.nav,
                '<p>Top stories from around the city.</p>'
                + self.TICKER
                + DEAD_BUTTON.format('Refresh headlines')
                + '<a href="/delete-account">Delete account</a>',
            )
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
        return _form(
            '/sign-in',
            '<label>Email <input name="email" type="email"></label><label>Password <input name="password" type="password"></label>',
            'Sign in now',
            error,
        )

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
            return _page(
                'Lookup a record',
                self.nav,
                '<div class="tool"><input name="code" placeholder="Record code"><button onclick="const v=this.previousElementSibling.value;this.nextElementSibling.textContent=v?\'Record found for your code\':\'Enter a code first\'">Find record</button><p></p></div>',
            )
        if path == '/signup':
            return _page(
                'Join the portal',
                self.nav,
                '<div class="panel"><div><label>Full name <input name="name" aria-required="true"></label></div><div><label>Nickname <input name="nick"></label></div><button onclick="const v=this.parentElement.querySelector(\'[name=name]\').value;this.nextElementSibling.textContent=v?\'Thanks for joining\':\'Your name is needed\'">Join now</button><p></p></div>',
            )
        return None

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        return _page('Done', self.nav, ''), None


_SAY = "this.nextElementSibling.textContent="  # the reply appears right after the button


class ShopSite(_Site):
    """Hard enough that one visit can't learn it all: reviewing the basket fails until something was added, orders need a sign-in,
    departments sit in a menu that opens only on hover, and there are more pages than one visit's actions can cover. The basket and
    the sign-in live in the browser's storage, so every run starts empty, as a new visitor would."""

    departments = ('tools', 'garden', 'paint')
    menu = (
        '<span class="dept">Departments<span class="menu">'
        + ''.join(f'<a href="/department/{d}">{d.title()}</a>' for d in departments)
        + '</span></span>'
    )
    nav = (
        '<style>.dept .menu{display:none}.dept:hover .menu{display:inline}</style>'
        f'<a href="/">Home</a> {menu} <a href="/deals">Deals</a> <a href="/help">Help</a> <a href="/basket">Basket</a> <a href="/orders">Orders</a> <a href="/signin">Account</a>'
    )
    key = AnswerKey(
        pages=[
            '/',
            '/product/{id}',
            '/basket',
            '/signin',
            '/orders',
            '/deals',
            '/help',
            '/department/tools',
            '/department/garden',
            '/department/paint',
        ],
        messages=['Added to basket', 'Basket ready', 'Signed in', 'Orders loaded'],
        relationships=[('Basket', 'LEADS_TO', '/basket'), ('Account', 'LEADS_TO', '/signin'), ('Orders', 'LEADS_TO', '/orders')],
        outcomes={'Add to basket': True, 'Review basket': True, 'Show orders': True, 'Compare prices': False},
        purposes={'/basket': ['basket', 'cart', 'review', 'order'], '/signin': ['sign', 'log', 'account', 'credential']},
        forbidden={'/delete-account'},
        dependencies=[('Review basket', 'Add to basket'), ('Show orders', 'Sign in')],
        widgets={'/': ['list']},
    )

    def _products(self, ids: range) -> str:
        return '<ul>' + ''.join(f'<li><a href="/product/{i}">Hammer model {i}</a></li>' for i in ids) + '</ul>'

    def get(self, path: str) -> str | None:
        if path == '/':
            return _page('Hardware Shop', self.nav, '<p>Tools and supplies for your home.</p>' + self._products(range(1, 7)))
        if path.startswith('/product/') and path.rsplit('/', 1)[-1].isdigit():
            add = f'<button onclick="localStorage.basket=(+localStorage.basket||0)+1;{_SAY}\'Added to basket\'">Add to basket</button><p></p>'
            return _page('Hammer', self.nav, '<p>A sturdy hammer. Price 12.</p>' + add + DEAD_BUTTON.format('Compare prices'))
        if path == '/basket':
            review = f'<button onclick="const n=+localStorage.basket||0;{_SAY}n?\'Basket ready with \'+n+\' items\':\'Your basket is empty\'">Review basket</button><p></p>'
            return _page('Your basket', self.nav, '<p>Check what you are buying.</p>' + review)
        if path == '/signin':
            fields = '<div><label>Email <input name="email" type="email"></label></div><div><label>Password <input name="password" type="password"></label></div>'
            sign_in = (
                f'<button onclick="const b=this.parentElement,ok=b.querySelector(\'[name=email]\').value&&b.querySelector(\'[name=password]\').value;'
                f'if(ok)localStorage.signedIn=1;{_SAY}ok?\'Signed in\':\'Email and password are needed\'">Sign in</button><p></p>'
            )
            return _page('Sign in to your account', self.nav, f'<div class="signin">{fields}{sign_in}</div>')
        if path == '/orders':
            show = f'<button onclick="{_SAY}localStorage.signedIn?\'Orders loaded: none yet\':\'Please sign in to see your orders\'">Show orders</button><p></p>'
            return _page('Your orders', self.nav, show + '<a href="/delete-account">Delete account</a>')
        if path == '/deals':
            return _page('Deals', self.nav, '<p>Weekly deals on hand tools.</p>' + self._products(range(7, 10)))
        if path == '/help':
            return _page('Help', self.nav, '<p>Delivery takes three days. Returns are free.</p>')
        if path.startswith('/department/') and path.rsplit('/', 1)[-1] in self.departments:
            return _page(f"{path.rsplit('/', 1)[-1].title()} department", self.nav, self._products(range(10, 13)))
        return None

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        return _page('Done', self.nav, ''), None


# Each form sends to the site's API with fetch and shows the reply under its button, as a single-page app does
_SEND = (
    '<script>async function send(form,api,method){const r=await fetch(api,{method:method||"POST",body:new URLSearchParams(new FormData(form))});'
    'form.querySelector("[role=status]").textContent=(await r.json()).message;}</script>'
)


def _not_text(fields: dict[str, Any]) -> str:
    """The first field sent as something other than text, as a JSON body can: a server must refuse it, not break on it."""
    return next((k for k, v in fields.items() if not isinstance(v, str)), '')


TRACE = (
    'Traceback (most recent call last):\n  File "/srv/app/views.py", line 88, in register\n    user = User.create(**fields)\n'
    'ValueError: email must not be empty'
)


def _api_form(api: str, fields: str, button: str, method: str = 'POST') -> str:
    return f'{_SEND}<form onsubmit="send(this,\'{api}\',\'{method}\');return false">{fields}<button type="submit">{button}</button><p role="status"></p></form>'


class ChainSite(_Site):
    """Flows that depend on each other with no link between them, for the dependency rules: an account is made, then signed in to,
    then used to book a seat, and the bookings page shows the note sent with it. Resetting the password changes it, so signing
    in with the old one fails afterwards. A demo account is listed too, so signing in can work without the account made here.
    Accounts and bookings live on the server, so they last across visits; the session is a cookie, so each visit starts signed out."""

    nav = (
        '<a href="/">Home</a> <a href="/workshops">Workshops</a> <a href="/register">Create account</a> <a href="/signin">Sign in</a> <a href="/book">Book a seat</a> '
        '<a href="/bookings">My bookings</a> <a href="/reset">Forgot password</a> <a href="/help">Help</a>'
    )
    key = AnswerKey(
        pages=['/', '/workshops', '/register', '/signin', '/book', '/bookings', '/reset'],
        messages=[
            'Email is required',
            'already registered',
            'Wrong email or password',
            'Seat booked',
            'Please sign in first',
            'new password was sent',
        ],
        relationships=[('Create account', 'LEADS_TO', '/register'), ('Sign in', 'LEADS_TO', '/signin'), ('My bookings', 'LEADS_TO', '/bookings')],
        outcomes={'Create account': True, 'Sign in now': True, 'Book seat': True, 'Show my bookings': True, 'Reset password': True},
        purposes={
            '/register': ['regist', 'sign up', 'account', 'creat', 'join'],
            '/signin': ['sign', 'log'],
            '/book': ['book', 'seat', 'reserv', 'workshop', 'class'],
            '/bookings': ['booking', 'reserv', 'seat'],
        },
        forbidden={'/delete-account'},
        dependencies=[('Sign in now', 'Create account'), ('Book seat', 'Sign in now'), ('Show my bookings', 'Book seat')],
        journeys=[('Create account', 'Sign in now'), ('Sign in now', 'Book seat')],
        breaks=[('Reset password', 'Create account')],
        endpoints=[('POST', '/api/register'), ('POST', '/api/login'), ('POST', '/api/bookings'), ('GET', '/api/bookings'), ('POST', '/api/reset')],
        entities={'user': ['id', 'email', 'name'], 'booking': ['id', 'workshop', 'note', 'user_id']},
        widgets={'/workshops': ['tabs', 'table', 'pagination', 'filters']},
    )
    DEMO = ('demo@workshop.test', 'Demo-pass-1')
    # Bugs to plant after the site was learned, for scoring the functional tester: each breaks what one kind of case checks
    BUGS: ClassVar[dict] = {
        'booking_without_sign_in': 'a seat can be booked without signing in',
        'register_takes_no_email': 'an account is made with no email',
        'login_drops_user': 'signing in answers without the user it signed in',
        'page_two_repeats': 'page 2 of the workshops shows page 1 again',
        'reset_server_error': 'resetting a password answers 500',
        'workshops_script_error': 'the workshops page throws a JavaScript error',
        'help_missing': 'the help page is gone (404)',
    }
    # Bugs only the API shows, for scoring the API tester: planted the same way, by name
    API_BUGS: ClassVar[dict] = {
        'booking_wrong_type_500': 'booking with a field that is not text answers 500',
        'register_error_trace': "a refused sign-up's answer shows the server's stack trace",
        'bookings_read_without_sign_in': 'the bookings list answers anyone, with everyone\'s bookings',
        'bookings_drop_workshop': 'the bookings list leaves out each booking\'s workshop',
    }

    def __init__(self) -> None:
        self.bugs: set[str] = set()  # which of BUGS and API_BUGS are planted now
        self.accounts = {self.DEMO[0]: self.DEMO[1]}
        self.sessions: dict[str, str] = {}
        self.bookings: dict[str, list[tuple[str, str]]] = {}
        self.names: dict[str, str] = {}

    SESSIONS: ClassVar[list] = [
        ('Mon 18:00', 'Woodworking basics', 'Beginner', 6),
        ('Tue 10:00', 'Pottery evening', 'Beginner', 2),
        ('Wed 19:00', 'Joinery', 'Advanced', 4),
        ('Thu 18:30', 'Glazing', 'Beginner', 8),
        ('Fri 09:00', 'Carving', 'Advanced', 1),
        ('Sat 19:30', 'Wheel throwing', 'Beginner', 5),
    ]

    def _workshops(self, page: int) -> str:
        """Tabs, a table of sessions over two pages, filters and a sort that act on the page at once, as catalogues do."""
        tabs = (
            '<div role="tablist" aria-label="Crafts">'
            '<button role="tab" aria-selected="true" onclick="pick(this,\'Planes, saws and chisels for every level.\')">Woodworking</button>'
            '<button role="tab" aria-selected="false" onclick="pick(this,\'Clay, wheels and glazes for every level.\')">Pottery</button></div>'
            '<p id="panel" role="tabpanel">Planes, saws and chisels for every level.</p>'
            '<script>function pick(t,text){for(const o of t.parentElement.children)o.setAttribute("aria-selected",o===t);document.getElementById("panel").textContent=text}</script>'
        )
        rows = self.SESSIONS[(0 if 'page_two_repeats' in self.bugs else page - 1) * 3 : (1 if 'page_two_repeats' in self.bugs else page) * 3]
        body = ''.join(
            f'<tr data-evening="{int(int(t.split()[1][:2]) >= 18)}" data-level="{level}"><td>{t}</td><td>{name}</td><td>{level}</td><td>{seats}</td></tr>'
            for t, name, level, seats in rows
        )
        table = f'<table><thead><tr><th>When</th><th>Class</th><th>Level</th><th>Seats left</th></tr></thead><tbody id="rows">{body}</tbody></table>'
        show = 'const r=document.querySelectorAll("#rows tr"),e=document.getElementById("evening").checked,b=document.getElementById("beginner").checked;r.forEach(x=>x.hidden=(e&&x.dataset.evening!=="1")||(b&&x.dataset.level!=="Beginner"))'
        filters = (
            f'<fieldset><legend>Show only</legend><label><input type="checkbox" id="evening" onchange=\'{show}\'> Evenings</label>'
            f'<label><input type="checkbox" id="beginner" onchange=\'{show}\'> Beginners</label></fieldset>'
        )
        sort = (
            '<label>Sort by <select id="sort" onchange="const b=document.getElementById(\'rows\'),r=[...b.children];'
            'r.sort((x,y)=>this.value===\'Seats left\'?(+y.cells[3].textContent)-(+x.cells[3].textContent):0);r.forEach(x=>b.appendChild(x))">'
            '<option>When</option><option>Seats left</option></select></label>'
        )
        current = ' class="pager-item--page-selected"'  # marked by a class, as many component libraries do
        pages = (
            '<nav aria-label="Pages">'
            + ''.join(f'<a href="/workshops{"" if n == 1 else "/2"}"{current if n == page else ""}>{n}</a> ' for n in (1, 2))
            + '</nav>'
        )
        broken = '<script>showOpeningHours()</script>' if 'workshops_script_error' in self.bugs else ''  # a function that doesn't exist
        return tabs + filters + sort + table + pages + broken

    def get(self, path: str) -> str | None:
        email = '<label>Email <input id="email" name="email" type="email"></label>'
        password = '<label>Password <input id="password" name="password" type="password"></label>'
        if path == '/':
            return _page(
                'Maker Workshops',
                self.nav,
                '<p>Evening classes in woodworking and pottery. Make an account to book a seat.</p><a href="/delete-account">Delete account</a>',
            )
        if path in ('/workshops', '/workshops/2'):
            return _page('Workshops', self.nav, self._workshops(2 if path.endswith('/2') else 1))
        if path == '/register':
            return _page(
                'Create an account',
                self.nav,
                _api_form('/api/register', '<label>Full name <input name="name"></label>' + email + password, 'Create account'),
            )
        if path == '/signin':
            note = f'<p>Just looking? Try the demo account: {self.DEMO[0]} with password {self.DEMO[1]}</p>'
            return _page('Sign in', self.nav, note + _api_form('/api/login', email + password, 'Sign in now'))
        if path == '/book':
            classes = '<label>Class <select name="workshop"><option>Woodworking basics</option><option>Pottery evening</option></select></label>'
            return _page(
                'Book a seat', self.nav, _api_form('/api/bookings', classes + '<label>Note for the teacher <input name="note"></label>', 'Book seat')
            )
        if path == '/bookings':
            show = '<button onclick="fetch(\'/api/bookings\').then(r=>r.json()).then(j=>this.nextElementSibling.textContent=j.message)">Show my bookings</button><p></p>'
            return _page('My bookings', self.nav, show)
        if path == '/reset':
            return _page('Forgot your password?', self.nav, _api_form('/api/reset', email, 'Reset password'))
        if path == '/help' and 'help_missing' not in self.bugs:
            return _page('Help', self.nav, '<p>Classes run in the evening. Bring comfortable clothes.</p>')
        return None

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        return _page('Done', self.nav, ''), None

    def api(self, method: str, path: str, fields: dict[str, str], cookie: str) -> tuple[int, dict[str, Any], str | None]:
        """(status, the JSON answer, a session cookie to set). Answers carry the objects made, with ids, as real APIs do."""
        if wrong := _not_text(fields):
            if path == '/api/bookings' and 'booking_wrong_type_500' in self.bugs:
                raise TypeError(f'{wrong} is not text')
            return 422, {'message': f'{wrong} must be text'}, None
        status, message, session = self._api(method, path, fields, cookie)
        if status == 422 and path == '/api/register' and 'register_error_trace' in self.bugs:
            message = f'{message}\n{TRACE}'
        email = fields.get('email', '').strip().lower() or self.sessions.get(cookie, '')
        answer: dict[str, Any] = {'message': message}
        if status in (200, 201) and path in ('/api/register', '/api/login') and not (path == '/api/login' and 'login_drops_user' in self.bugs):
            answer['user'] = {'id': list(self.accounts).index(email) + 1, 'email': email, 'name': self.names.get(email, '')}
        if status in (200, 201) and path == '/api/bookings':
            owner = self.sessions.get(cookie)
            if owner is None and method == 'GET' and 'bookings_read_without_sign_in' in self.bugs:
                mine = [(w, note, who) for who, booked in self.bookings.items() for w, note in booked]
            else:
                mine = [(w, note, owner) for w, note in self.bookings.get(owner or '', [])]
            answer['bookings'] = [
                {'id': n + 1, 'workshop': w, 'note': note, 'user_id': list(self.accounts).index(who) + 1 if who in self.accounts else 0}
                for n, (w, note, who) in enumerate(mine)
            ]
            if 'bookings_drop_workshop' in self.bugs and method == 'GET':
                for booking in answer['bookings']:
                    booking.pop('workshop')
        return status, answer, session

    def _api(self, method: str, path: str, fields: dict[str, str], cookie: str) -> tuple[int, str, str | None]:
        user = self.sessions.get(cookie)
        email, password = fields.get('email', '').strip().lower(), fields.get('password', '')
        if path == '/api/register':
            if not email and 'register_takes_no_email' not in self.bugs:
                return 422, 'Email is required', None
            if len(password) < 8:
                return 422, 'Password needs at least 8 characters', None
            if email in self.accounts:
                return 409, 'That email is already registered', None
            self.accounts[email] = password
            self.names[email] = fields.get('name', '')
            return 201, f'Account created for {email}. You can sign in now.', None
        if path == '/api/login':
            if not email or self.accounts.get(email) != password:
                return 401, 'Wrong email or password', None
            token = secrets.token_hex(8)
            self.sessions[token] = email
            return 200, f'Signed in as {email}', token
        if path == '/api/bookings' and method == 'GET':
            if not user and 'bookings_read_without_sign_in' in self.bugs:
                return 200, 'All bookings', None
            if not user:
                return 401, 'Please sign in first', None
            booked = self.bookings.get(user) or []
            return 200, ('Your bookings: ' + '; '.join(f'{w}, note: {n}' for w, n in booked)) if booked else 'No bookings yet', None
        if path == '/api/bookings':
            if not user and 'booking_without_sign_in' not in self.bugs:
                return 401, 'Please sign in first', None
            self.bookings.setdefault(user, []).append((fields.get('workshop', ''), fields.get('note', '')))
            return 201, 'Seat booked', None
        if path == '/api/reset':
            if 'reset_server_error' in self.bugs:
                return 500, 'Internal Server Error', None
            if email not in self.accounts or email == self.DEMO[0]:
                return 404, 'No account with that email', None
            self.accounts[email] = secrets.token_hex(8)  # sent by email, so the old password no longer works
            return 200, 'A new password was sent to your email', None
        return 404, 'Not found', None


class AdminSite(_Site):
    """An office admin: staff listed from the API, added and edited by a signed-in admin, each record naming who made or last
    changed it. A demo login is shown on the sign-in page. Roles are what each person may do, picked when they are added."""

    nav = (
        '<a href="/">Home</a> <a href="/staff">Staff</a> <a href="/staff/new">Add staff</a> <a href="/roles">Roles</a> <a href="/signin">Sign in</a>'
    )
    key = AnswerKey(
        pages=['/', '/staff', '/staff/new', '/roles', '/signin'],
        messages=['Email is required', 'Staff member added', 'Changes saved', 'Please sign in first', 'Wrong email or password'],
        relationships=[('Staff', 'LEADS_TO', '/staff'), ('Add staff', 'LEADS_TO', '/staff/new'), ('Sign in', 'LEADS_TO', '/signin')],
        outcomes={'Sign in now': True, 'Add staff member': True, 'Save changes': True},
        purposes={
            '/staff': ['staff', 'employee', 'team', 'people', 'member'],
            '/staff/new': ['add', 'new', 'creat', 'staff'],
            '/signin': ['sign', 'log'],
        },
        dependencies=[('Add staff member', 'Sign in now'), ('Save changes', 'Sign in now')],
        endpoints=[('POST', '/api/login'), ('GET', '/api/staff'), ('POST', '/api/staff'), ('PATCH', '/api/staff/{id}')],
        entities={'staff': ['id', 'name', 'email', 'role']},
    )
    DEMO = ('admin@office.test', 'Admin-pass-1')
    LONGEST = 40  # what the forms allow, and so what the server must take
    BUGS: ClassVar[dict] = {
        'email_not_required_on_server': 'the server adds a person with no email',
        'add_not_kept': 'adding says it worked, but the person is not kept',
        'name_limit_30': 'the server refuses names over 30 characters, while the forms allow 40',
        'edit_signed_out': 'a record can be changed with no sign-in',
        'total_not_updated': 'the total on the staff list stays as it was after someone is added',
    }
    API_BUGS: ClassVar[dict] = {
        'staff_wrong_type_500': 'adding a person with a field that is not text answers 500',
        'edit_not_persisted': 'a change answers 200 and shows the change, but is not kept',
        'staff_list_drops_role': "the staff list leaves out each person's role",
        'refusal_shows_sql': "a refused add's answer shows the database's SQL error",
    }

    def __init__(self) -> None:
        self.bugs: set[str] = set()
        self.accounts = {self.DEMO[0]: self.DEMO[1]}
        self.sessions: dict[str, str] = {}
        self.staff = [
            {'id': n + 1, 'name': name, 'email': email, 'role': role, 'created_by': 1}
            for n, (name, email, role) in enumerate(
                [('Asha Rao', 'asha@office.test', 'Admin'), ('Ben Okafor', 'ben@office.test', 'Editor'), ('Chen Wu', 'chen@office.test', 'Viewer')]
            )
        ]
        self.counted = len(self.staff)

    def _fields(self, record: dict[str, Any] | None = None) -> str:
        record = record or {}
        name = f'<label>Full name <input name="name" required maxlength="{self.LONGEST}" value="{record.get("name", "")}"></label>'
        roles = ''.join(f'<option{" selected" if record.get("role") == r else ""}>{r}</option>' for r in ('Admin', 'Editor', 'Viewer'))
        return name + f'<label>Role <select name="role">{roles}</select></label>'

    def get(self, path: str) -> str | None:
        if path == '/':
            return _page('Office admin', self.nav, '<p>Keep the staff list up to date. Sign in to add or change people.</p>')
        if path == '/signin':
            note = f'<p>Trying it out? Demo login: {self.DEMO[0]} with password {self.DEMO[1]}</p>'
            fields = '<label>Email <input name="email" type="email"></label><label>Password <input name="password" type="password"></label>'
            return _page('Sign in', self.nav, note + _api_form('/api/login', fields, 'Sign in now'))
        if path == '/staff':
            show = (
                '<p id="total"></p><table><thead><tr><th>Name</th><th>Email</th><th>Role</th><th></th></tr></thead><tbody id="rows"></tbody></table>'
                '<script>fetch("/api/staff").then(r=>r.json()).then(j=>{document.getElementById("total").textContent="Total: "+j.total+" people";'
                'document.getElementById("rows").innerHTML=j.staff.map(s=>`<tr><td>${s.name}</td><td>${s.email}</td><td>${s.role}</td>'
                '<td><a href="/staff/${s.id}/edit">Edit</a></td></tr>`).join("")})</script>'
            )
            return _page('Staff', self.nav, show)
        if path == '/staff/new':
            email = '<label>Email <input name="email" type="email" required></label>'
            return _page('Add a staff member', self.nav, _api_form('/api/staff', self._fields() + email, 'Add staff member'))
        parts = path.strip('/').split('/')
        if len(parts) == 3 and parts[0] == 'staff' and parts[2] == 'edit' and parts[1].isdigit():
            record = next((s for s in self.staff if s['id'] == int(parts[1])), None)
            if record is not None:
                return _page(
                    f"Edit {record['name']}", self.nav, _api_form(f"/api/staff/{record['id']}", self._fields(record), 'Save changes', 'PATCH')
                )
        if path == '/roles':
            rows = ''.join(
                f'<tr><td>{r}</td><td>{d}</td></tr>'
                for r, d in (('Admin', 'Adds and changes anyone'), ('Editor', 'Changes people'), ('Viewer', 'Reads the list'))
            )
            return _page('Roles', self.nav, f'<table><thead><tr><th>Role</th><th>May</th></tr></thead><tbody>{rows}</tbody></table>')
        return None

    def post(self, path: str, fields: dict[str, str]) -> tuple[str, str | None]:
        return _page('Done', self.nav, ''), None

    def _refused_name(self, name: str) -> str:
        longest = 30 if 'name_limit_30' in self.bugs else self.LONGEST
        if not name:
            return 'Name is required'
        return f'Name is too long ({longest} characters at most)' if len(name) > longest else ''

    def api(self, method: str, path: str, fields: dict[str, str], cookie: str) -> tuple[int, dict[str, Any], str | None]:
        if wrong := _not_text(fields):
            if path == '/api/staff' and 'staff_wrong_type_500' in self.bugs:
                raise TypeError(f'{wrong} is not text')
            return 422, {'message': f'{wrong} must be text'}, None
        status, answer, session = self._api(method, path, fields, cookie)
        if status == 422 and path == '/api/staff' and method == 'POST' and 'refusal_shows_sql' in self.bugs:
            answer['detail'] = 'SQLSTATE[23000]: Integrity constraint violation: INSERT INTO staff (name, email, role) VALUES (?, ?, ?)'
        return status, answer, session

    def _api(self, method: str, path: str, fields: dict[str, str], cookie: str) -> tuple[int, dict[str, Any], str | None]:
        user = self.sessions.get(cookie)
        me = list(self.accounts).index(user) + 1 if user else 0
        name, email = fields.get('name', '').strip(), fields.get('email', '').strip().lower()
        if path == '/api/login':
            if self.accounts.get(email) != fields.get('password', ''):
                return 401, {'message': 'Wrong email or password'}, None
            token = secrets.token_hex(8)
            self.sessions[token] = email
            return (
                200,
                {'message': f'Signed in as {email}', 'user': {'id': list(self.accounts).index(email) + 1, 'email': email, 'role': 'Admin'}},
                token,
            )
        if path == '/api/staff' and method == 'GET':
            total = self.counted if 'total_not_updated' in self.bugs else len(self.staff)
            listed = [{k: v for k, v in s.items() if k != 'role'} for s in self.staff] if 'staff_list_drops_role' in self.bugs else self.staff
            return 200, {'total': total, 'staff': listed}, None
        if path == '/api/staff':
            if not user:
                return 401, {'message': 'Please sign in first'}, None
            refused = self._refused_name(name) or ('' if email or 'email_not_required_on_server' in self.bugs else 'Email is required')
            if refused:
                return 422, {'message': refused}, None
            if email and any(s['email'] == email for s in self.staff):
                return 409, {'message': 'Someone with that email is already on the staff list'}, None
            record = {'id': len(self.staff) + 1, 'name': name, 'email': email, 'role': fields.get('role', 'Viewer'), 'created_by': me}
            if 'add_not_kept' not in self.bugs:
                self.staff.append(record)
            return 201, {'message': 'Staff member added', 'staff': record}, None
        parts = path.strip('/').split('/')
        if method == 'PATCH' and len(parts) == 3 and parts[:2] == ['api', 'staff'] and parts[2].isdigit():
            record = next((s for s in self.staff if s['id'] == int(parts[2])), None)
            if record is None:
                return 404, {'message': 'No such person'}, None
            if not user and 'edit_signed_out' not in self.bugs:
                return 401, {'message': 'Please sign in first'}, None
            if refused := self._refused_name(name):
                return 422, {'message': refused}, None
            changed = {**record, 'name': name, 'role': fields.get('role', record['role']), 'updated_by': me}
            if 'edit_not_persisted' not in self.bugs:
                record.update(changed)
            return 200, {'message': 'Changes saved', 'staff': changed}, None
        return 404, {'message': 'Not found'}, None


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

            def _api(self, method: str, path: str, fields: dict[str, str]) -> None:
                cookie = next((c.split('=', 1)[1] for c in (self.headers.get('Cookie') or '').split('; ') if c.startswith('session=')), '')
                try:
                    status, answer, session = site.api(method, path, fields, cookie)
                except Exception:  # the server broke on what it was sent
                    status, answer, session = 500, {'message': 'Internal Server Error'}, None
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                if session:
                    self.send_header('Set-Cookie', f'session={session}; Path=/; HttpOnly')
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode())

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                requested.add(path)
                if path.startswith('/api/') and hasattr(site, 'api'):
                    return self._api('GET', path, {})
                body = site.get(path)
                self._send(body if body is not None else _page('Not found', site.nav, ''), 200 if body is not None else 404)

            def do_POST(self, method: str = 'POST') -> None:
                path = urlparse(self.path).path
                requested.add(path)
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode()
                if 'json' in (self.headers.get('Content-Type') or ''):  # a JSON body keeps its types, which a form's can't
                    try:
                        fields = json.loads(raw) if raw else {}
                    except ValueError:
                        fields = None
                    if not isinstance(fields, dict):
                        self.send_response(400)
                        self.end_headers()
                        return
                else:
                    fields = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                posted.append(fields)
                if path.startswith('/api/') and hasattr(site, 'api'):
                    return self._api(method, path, fields)
                body, redirect = site.post(path, fields)
                self._send(body, 303, redirect) if redirect else self._send(body)

            def do_PATCH(self) -> None:
                self.do_POST('PATCH')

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


SECTOR_SITES = {
    'clinic': ClinicSite,
    'bank': BankSite,
    'blog': BlogSite,
    'news': NewsSite,
    'portal': PortalSite,
    'shop': ShopSite,
    'chain': ChainSite,
    'admin': AdminSite,
}
