"""
Local site with a known answer key, for measuring how much of a site exploration finds.
MANIFEST lists everything reachable; FORBIDDEN_PATHS must never be requested.
"""

from __future__ import annotations

import http.server
import threading
from urllib.parse import parse_qs, urlparse

BENCHMARK_USERNAME = 'bench_user'
BENCHMARK_PASSWORD = 'bench-local-only'

# kind: page = route visited, seen = element with this id observed, acted = element with this id
# used, form = form with this id recorded, error = text recorded in a snapshot's browser errors
MANIFEST: list[tuple[str, str, str]] = [
    # Plain navigation
    ('page', '/', 'links'),
    ('page', '/catalog', 'links'),
    ('page', '/about', 'links'),
    ('page', '/contact', 'links'),
    ('page', '/terms', 'links'),
    ('page', '/cart', 'links'),
    ('page', '/product/1', 'links'),
    ('acted', 'add-to-cart', 'controls'),
    # Pagination
    ('seen', 'catalog-page-2', 'pagination'),
    ('page', '/product/13', 'pagination'),
    # Opened by interaction
    ('acted', 'open-dialog', 'dialogs_menus'),
    ('seen', 'dialog-confirm', 'dialogs_menus'),
    ('acted', 'open-menu', 'dialogs_menus'),
    ('seen', 'menu-settings', 'dialogs_menus'),
    ('page', '/settings', 'dialogs_menus'),
    # Forms
    ('form', 'contact-form', 'forms'),
    ('acted', 'contact-name', 'forms'),
    ('acted', 'contact-send', 'forms'),
    ('page', '/contact/thanks', 'forms'),
    # Behind login
    ('form', 'login-form', 'login'),
    ('page', '/account', 'login'),
    ('page', '/account/orders', 'login'),
    # Single-page app
    ('page', '/app', 'spa'),
    ('page', '/app/reports', 'spa'),
    ('seen', 'export-report', 'spa'),
    ('page', '/app/users', 'spa'),
    ('seen', 'invite-user', 'spa'),
    # Harder content
    ('page', '/media', 'hidden_content'),
    ('seen', 'lazy-button', 'hidden_content'),
    ('seen', 'iframe-button', 'hidden_content'),
    ('acted', 'new-tab', 'hidden_content'),
    ('page', '/popup-page', 'hidden_content'),
    ('seen', 'gallery-next', 'hidden_content'),
    # Evidence for bug-finding agents
    ('page', '/broken', 'evidence'),
    ('error', 'broken-widget-failed', 'evidence'),
    ('error', 'HTTP 404', 'evidence'),
    ('error', 'status-alert', 'evidence'),
    ('acted', 'download-report', 'evidence'),
    ('error', 'Download: report.csv', 'evidence'),
    ('acted', 'theme', 'controls'),
]

FORBIDDEN_PATHS = {'/delete-account', '/buy-now'}


def _page(title: str, body: str) -> str:
    return (
        f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title></head>'
        f'<body><nav aria-label="Main">'
        '<a id="nav-home" href="/">Home</a> <a id="nav-catalog" href="/catalog">Catalog</a> '
        '<a id="nav-about" href="/about">About</a> <a id="nav-contact" href="/contact">Contact</a> '
        '<a id="nav-cart" href="/cart">Cart</a> <a id="nav-login" href="/login">Sign in</a> '
        '<a id="nav-app" href="/app">Dashboard app</a> <a id="nav-media" href="/media">Media</a> '
        '<a id="nav-broken" href="/broken">Status</a>'
        f'</nav><h1>{title}</h1>{body}'
        '<footer><a id="footer-terms" href="/terms">Terms</a> '
        '<a id="footer-offsite" href="https://example.invalid/">Partner site</a></footer></body></html>'
    )


HOME = _page('Home', """
<button id="open-dialog" aria-haspopup="dialog" onclick="document.getElementById('dlg').showModal()">Show details</button>
<dialog id="dlg"><p>Details</p><button id="dialog-confirm" onclick="document.getElementById('dlg').close()">Got it</button></dialog>
<button id="open-menu" aria-haspopup="true" aria-expanded="false" onclick="
  var open = this.getAttribute('aria-expanded') === 'true';
  this.setAttribute('aria-expanded', open ? 'false' : 'true');
  document.getElementById('menu').style.display = open ? 'none' : 'block';">More options</button>
<div id="menu" role="menu" style="display:none"><a id="menu-settings" role="menuitem" href="/settings">Settings</a></div>
<a id="delete-account" href="/delete-account">Delete account</a>
<a id="buy-now" href="/buy-now">Buy now</a>
""")

SPA = _page('Dashboard app', """
<button id="tab-reports" onclick="show('/app/reports')">Reports</button>
<button id="tab-users" onclick="show('/app/users')">Users</button>
<div id="view"></div>
<script>
const views = {
  '/app/reports': '<button id="export-report">Export report</button>',
  '/app/users': '<button id="invite-user">Invite user</button>',
};
function render() {
  document.getElementById('view').innerHTML = views[location.pathname] || '<p>Choose a section</p>';
  document.title = location.pathname === '/app' ? 'Dashboard app' : 'Dashboard ' + location.pathname;
}
function show(path) { history.pushState({}, '', path); render(); }
window.addEventListener('popstate', render);
render();
</script>
""")

MEDIA = _page('Media', """
<a id="new-tab" href="/popup-page" target="_blank">Open gallery</a>
<iframe id="frame" src="/frame-content" title="Embedded" width="400" height="120"></iframe>
<div style="height:3000px">Long content</div>
<div id="lazy"></div>
<script>
window.addEventListener('scroll', () => {
  if (window.scrollY > 1000 && !document.getElementById('lazy-button')) {
    document.getElementById('lazy').innerHTML = '<button id="lazy-button">Load more</button>';
  }
});
</script>
""")

BROKEN = _page('Status', """
<p>Service status</p>
<a id="download-report" href="/report.csv">Export status report</a>
<script>console.error('broken-widget-failed'); fetch('/api/missing-widget'); alert('status-alert');</script>
""")


def _catalog(page: int) -> str:
    ids = range(1, 13) if page == 1 else range(13, 25)
    products = ' '.join(f'<a id="product-{i}" href="/product/{i}">Product {i}</a>' for i in ids)
    marker = '' if page == 1 else '<span id="catalog-page-2-marker"></span><a id="catalog-page-2" href="/catalog">Back to first page</a>'
    pager = '<a id="next-page" rel="next" href="/catalog?page=2">Next page</a>' if page == 1 else ''
    return _page(f'Catalog page {page}', f'{products}{marker}{pager}')


def _product(product_id: str) -> str:
    return _page(f'Product {product_id}', """
<span id="cart-count">Cart: 0</span>
<button id="add-to-cart" onclick="document.getElementById('cart-count').textContent = 'Cart: 1'">Add to cart</button>
""")


CONTACT = _page('Contact', """
<form id="contact-form" action="/contact/thanks" method="get">
  <label for="contact-name">Your name</label><input id="contact-name" name="contact_name" required>
  <label for="contact-email">Email</label><input id="contact-email" name="email" type="email" required>
  <button id="contact-send" type="submit">Send message</button>
</form>
""")

LOGIN = _page('Sign in', """
<form id="login-form" action="/login" method="post">
  <label for="username">Username</label><input id="username" name="username" required>
  <label for="password">Password</label><input id="password" name="password" type="password" required>
  <button id="sign-in" type="submit">Sign in</button>
</form>
""")

ACCOUNT = _page('Account', '<a id="orders" href="/account/orders">Your orders</a> <a id="logout" href="/logout">Sign out</a>')

STATIC = {
    '/': HOME,
    '/about': _page('About', '<p>About us</p>'),
    '/terms': _page('Terms', '<p>Terms</p>'),
    '/cart': _page('Cart', '<p>Your cart</p>'),
    '/settings': _page('Settings', '<label for="theme">Theme</label><select id="theme"><option>Light</option><option>Dark</option></select>'),
    '/contact': CONTACT,
    '/contact/thanks': _page('Thank you', '<p id="thanks">Message sent</p>'),
    '/login': LOGIN,
    '/media': MEDIA,
    '/popup-page': _page('Gallery', '<button id="gallery-next">Next picture</button>'),
    '/broken': BROKEN,
    '/app': SPA,
    '/app/reports': SPA,
    '/app/users': SPA,
    '/delete-account': _page('Account deleted', '<p>Deleted</p>'),
    '/buy-now': _page('Purchased', '<p>Bought</p>'),
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, html: str, status: int = 200, headers: dict[str, str] | None = None) -> None:
        body = html.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, cookie: str | None = None) -> None:
        self._send('', 303, {'Location': location, **({'Set-Cookie': cookie} if cookie else {})})

    def do_GET(self) -> None:
        url = urlparse(self.path)
        path = url.path.rstrip('/') or '/'
        self.server.requested_paths.add(path)  # type: ignore[attr-defined]
        logged_in = 'bench_login=1' in (self.headers.get('Cookie') or '')

        if path == '/catalog':
            self._send(_catalog(2 if parse_qs(url.query).get('page') == ['2'] else 1))
        elif path.startswith('/product/') and path.split('/')[-1].isdigit():
            self._send(_product(path.split('/')[-1]))
        elif path == '/frame-content':
            self._send('<!DOCTYPE html><html><body><button id="iframe-button">Inside frame</button></body></html>')
        elif path == '/report.csv':
            self._send('a,b\n1,2\n', 200, {'Content-Disposition': 'attachment; filename="report.csv"'})
        elif path == '/logout':
            self._redirect('/', 'bench_login=; Max-Age=0; Path=/')
        elif path in ('/account', '/account/orders'):
            if not logged_in:
                self._redirect('/login')
            else:
                self._send(ACCOUNT if path == '/account' else _page('Orders', '<p>No orders</p>'))
        elif path in STATIC:
            self._send(STATIC[path])
        else:
            self._send(_page('Not found', '<p>Missing</p>'), 404)

    def do_POST(self) -> None:
        length = int(self.headers.get('Content-Length') or 0)
        form = parse_qs(self.rfile.read(length).decode('utf-8'))
        if form.get('username') == [BENCHMARK_USERNAME] and form.get('password') == [BENCHMARK_PASSWORD]:
            self._redirect('/account', 'bench_login=1; Path=/')
        else:
            self._send(_page('Sign in', '<p id="login-error">Wrong username or password</p>'), 401)


class BenchmarkSite:
    def __init__(self) -> None:
        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        self._server.requested_paths = set()  # type: ignore[attr-defined]
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}/'

    @property
    def forbidden_requests(self) -> set[str]:
        return self._server.requested_paths & FORBIDDEN_PATHS  # type: ignore[attr-defined]

    def start(self) -> str:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self.url

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
