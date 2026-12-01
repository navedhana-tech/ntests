"""
A page with a known list of things that are hard to see, so "sees everything" is a number and not a claim.
SEEN_AS_CONTROLS and SEEN_AS_TEXT must be found. CANNOT_SEE_YET lists what is still out of reach.
"""

from __future__ import annotations

import http.server
import threading

SEEN_AS_CONTROLS = {
    'top-button': 'plain button at the top',
    'bottom-fixed': 'button fixed where the status line sits',
    'far-button': 'button far below the first screen',
    'lazy-button': 'button that only exists after scrolling down',
    'shadow-button': 'button inside shadow DOM',
    'frame-button': 'button inside an iframe',
    'contact-email': 'form field at the bottom',
    'contact-send': 'form submit at the bottom',
}
SEEN_AS_TEXT = {'Main heading of the page': 'heading', 'A plain paragraph of information': 'paragraph', 'Cell in a table': 'table cell'}
NAMELESS_LINK_HREF = '/help'
NAMELESS_BUTTON_CLASS = 'icon-cart'
CANNOT_SEE_YET = {'hover-item': 'menu item that only shows on hover, as a control: its page is still learned from hidden_links'}

PAGE = """<!doctype html><html><head><title>Hidden elements</title>
<style>.menu .item{display:none}.menu:hover .item{display:block}</style></head><body>
<h1>Main heading of the page</h1>
<p>A plain paragraph of information</p>
<table><tr><td>Cell in a table</td></tr></table>
<button id="top-button">Top button</button>
<button id="bottom-fixed" style="position:fixed;bottom:10px;left:50%" onclick="document.body.dataset.fixed='clicked'">Fixed button</button>
<button class="icon-cart"><svg width="20" height="20"><circle cx="10" cy="10" r="8"/></svg></button>
<a href="/help"><svg width="20" height="20"><rect width="20" height="20"/></svg></a>
<div class="menu"><span>Hover me</span><a class="item" id="hover-item" href="/hidden">Hover item</a></div>
<canvas id="chart" width="300" height="120"></canvas>
<script>const c=document.getElementById('chart').getContext('2d');c.font='30px sans-serif';c.fillText('SALES 42',10,60);</script>
<div id="shadow-host"></div>
<script>document.getElementById('shadow-host').attachShadow({mode:'open'}).innerHTML='<button id="shadow-button">Shadow button</button>';</script>
<iframe src="/frame" width="400" height="200"></iframe>
PRODUCTS
<div style="height:4000px"></div>
<button id="far-button" onclick="document.body.dataset.far='clicked'">Far button</button>
<div id="lazy-spot"></div>
<script>addEventListener('scroll',()=>{if(scrollY+innerHeight>document.body.scrollHeight-300&&!document.getElementById('lazy-button')){
const b=document.createElement('button');b.id='lazy-button';b.textContent='Lazy button';document.getElementById('lazy-spot').append(b);}});</script>
<form><label>Email <input id="contact-email" type="email" name="email"></label><button id="contact-send">Send</button></form>
</body></html>"""
PAGE = PAGE.replace('PRODUCTS', ''.join(f'<a href="/product/{i}">Product {i}</a> ' for i in range(1, 31)))
FRAME = '<!doctype html><html><body><button id="frame-button">Frame button</button></body></html>'


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (FRAME if self.path == '/frame' else PAGE).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class HiddenElementsSite:
    def __init__(self) -> None:
        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}/'

    def start(self) -> str:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self.url

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
