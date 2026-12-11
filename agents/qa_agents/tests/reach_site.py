"""
A bench site for phase 5: does the shop work in every browser, on a phone, and in every language it offers? Clean by default:
then nothing must be found in any browser, size or locale, and anything found is a false alarm.

It speaks English, German, Arabic (right to left) and Japanese, by the browser's Accept-Language, with every string translated
and dates and prices written the locale's way. Its pages fit a phone, with targets big enough to tap.

Faults to plant:
- engine_break: Save details reads navigator.userAgentData, which only Chromium has, so in Firefox and WebKit the details are
  never sent. A compatibility bug of those engines.
- mobile_overflow: the products table has a fixed 720px width, so a phone scrolls sideways.
- tiny_tap: the basket's remove buttons are 14px icons side by side.
- missing_translation: the delivery page's note stays in English in German.
- rtl_mirror: in Arabic, the main menu is forced left to right.
- wrong_date: in German, the order date is written the US way (11/22/2033).
"""

from __future__ import annotations

import html
import http.server
import json
import threading
from dataclasses import dataclass
from typing import Any


@dataclass
class Planted:
    name: str
    area: str  # compatibility, mobile or localization
    page: str
    rules: tuple[str, ...]
    where: str = ''  # the browser, device or locale it shows in


FAULTS: dict[str, Planted] = {p.name: p for p in [
    Planted('engine_break', 'compatibility', '/order', ('broken-in-browser',), 'firefox'),
    Planted('mobile_overflow', 'mobile', '/products', ('horizontal-overflow',), 'phone'),
    Planted('tiny_tap', 'mobile', '/basket', ('target-size',), 'phone'),
    Planted('missing_translation', 'localization', '/delivery', ('untranslated',), 'de-DE'),
    Planted('rtl_mirror', 'localization', '/', ('rtl-not-mirrored',), 'ar-SA'),
    Planted('wrong_date', 'localization', '/order', ('date-format',), 'de-DE'),
]}
PAGES = ('/', '/products', '/basket', '/delivery', '/order')
LANGS = ('en', 'de', 'ar', 'ja')
WORDS: dict[str, dict[str, str]] = {
    'home': {'en': 'Home', 'de': 'Startseite', 'ar': 'الرئيسية', 'ja': 'ホーム'},
    'products': {'en': 'Products', 'de': 'Produkte', 'ar': 'المنتجات', 'ja': '製品'},
    'basket': {'en': 'Basket', 'de': 'Warenkorb', 'ar': 'السلة', 'ja': 'カート'},
    'delivery_page': {'en': 'Delivery', 'de': 'Lieferung', 'ar': 'التوصيل', 'ja': '配送'},
    'order': {'en': 'Order', 'de': 'Bestellung', 'ar': 'الطلب', 'ja': '注文'},
    'welcome': {'en': 'Welcome to the tool shop', 'de': 'Willkommen im Werkzeugladen', 'ar': 'مرحبا بكم في متجر الأدوات', 'ja': '工具店へようこそ'},
    'intro': {'en': 'Good tools for every job, delivered fast.', 'de': 'Gutes Werkzeug für jede Arbeit, schnell geliefert.',
              'ar': 'أدوات جيدة لكل عمل، توصيل سريع.', 'ja': 'あらゆる仕事に良い工具を、すぐにお届けします。'},
    'drill': {'en': 'Cordless drill', 'de': 'Akkubohrer', 'ar': 'مثقاب لاسلكي', 'ja': 'コードレスドリル'},
    'saw': {'en': 'Hand saw', 'de': 'Handsäge', 'ar': 'منشار يدوي', 'ja': '手のこぎり'},
    'remove': {'en': 'Remove', 'de': 'Entfernen', 'ar': 'إزالة', 'ja': '削除'},
    'delivery': {'en': 'Delivery takes two to three working days.', 'de': 'Die Lieferung dauert zwei bis drei Werktage.',
                 'ar': 'يستغرق التوصيل يومين إلى ثلاثة أيام عمل.', 'ja': '配送には2〜3営業日かかります。'},
    'name': {'en': 'Your name', 'de': 'Ihr Name', 'ar': 'اسمك', 'ja': 'お名前'},
    'place': {'en': 'Save details', 'de': 'Angaben speichern', 'ar': 'حفظ البيانات', 'ja': '保存する'},
    'placed': {'en': 'Details saved', 'de': 'Angaben gespeichert', 'ar': 'تم حفظ البيانات', 'ja': '保存しました'},
    'date': {'en': 'Order date', 'de': 'Bestelldatum', 'ar': 'تاريخ الطلب', 'ja': '注文日'},
    'price': {'en': 'Price', 'de': 'Preis', 'ar': 'السعر', 'ja': '価格'},
    'total': {'en': 'Total', 'de': 'Summe', 'ar': 'المجموع', 'ja': '合計'},
}
DATES = {'en': '11/22/2033', 'de': '22.11.2033', 'ar': '22/11/2033', 'ja': '2033/11/22'}
PRICES = {'en': '$1,234.50', 'de': '1.234,50 €', 'ar': '1,234.50 US$', 'ja': '￥1,235'}

STYLE = """*{box-sizing:border-box}body{font-family:sans-serif;margin:0;font-size:16px;color:#1a1a1a}header,main{padding:12px}
nav{display:flex;flex-wrap:wrap;gap:12px}nav a{display:inline-block;padding:10px 4px;color:#0645ad}
button{font-size:16px;min-height:44px;padding:8px 16px;background:#0b5394;color:#fff;border:0;border-radius:4px}
input{font-size:16px;min-height:44px;padding:8px;width:100%;max-width:320px}table{border-collapse:collapse;width:100%;max-width:100%}
td,th{border:1px solid #999;padding:8px;text-align:start}.items{display:flex;gap:16px;flex-wrap:wrap}"""


class ReachSite:
    def __init__(self, faults: set[str] | None = None):
        self.faults = set(faults or ())
        unknown = self.faults - set(FAULTS)
        if unknown:
            raise ValueError(f'no fault {", ".join(sorted(unknown))}')
        self.orders: list[dict[str, Any]] = []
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

    @staticmethod
    def lang_of(header: str) -> str:
        for part in header.split(','):
            code = part.split(';')[0].strip().lower()[:2]
            if code in LANGS:
                return code
        return 'en'

    def _page(self, lang: str, title: str, body: str, script: str = '') -> str:
        w = lambda key: WORDS[key][lang]
        rtl = lang == 'ar'
        nav_style = ' style="direction:ltr"' if rtl and 'rtl_mirror' in self.faults else ''
        key = lambda p: {'delivery': 'delivery_page', '': 'home'}.get(p.strip('/'), p.strip('/'))
        nav = ''.join(f'<a href="{p}">{html.escape(w(key(p)))}</a>' for p in PAGES)
        return (f'<!doctype html><html lang="{lang}" dir="{"rtl" if rtl else "ltr"}"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title><style>{STYLE}</style></head>'
                f'<body><header><nav aria-label="Main"{nav_style}>{nav}</nav></header><main><h1>{html.escape(title)}</h1>{body}</main>'
                f'{script}</body></html>')

    def _body(self, path: str, lang: str) -> tuple[str, str, str]:
        w = lambda key: WORDS[key][lang]
        if path == '/':
            return w('welcome'), f'<p>{w("intro")}</p>', ''
        if path == '/products':
            width = ' style="width:720px;max-width:none"' if 'mobile_overflow' in self.faults else ''
            rows = ''.join(f'<tr><td>{w(k)}</td><td>{PRICES[lang]}</td></tr>' for k in ('drill', 'saw'))
            return w('products'), f'<table{width}><tr><th>{w("products")}</th><th>{w("price")}</th></tr>{rows}</table>', ''
        if path == '/basket':
            small = 'tiny_tap' in self.faults
            style = ' style="min-height:0;width:14px;height:14px;padding:0;font-size:10px"' if small else ''
            plus = lambda k: f'<button aria-label="+1 {w(k)}"{style}>+</button>' if small else ''
            items = ''.join(f'<li>{w(k)} <button aria-label="{w("remove")} {w(k)}"{style}>{"×" if small else w("remove")}</button>{plus(k)}</li>'
                            for k in ('drill', 'saw'))
            return w('basket'), f'<ul>{items}</ul><p>{w("total")}: {PRICES[lang]}</p>', ''
        if path == '/delivery':
            note = WORDS['delivery']['en'] if 'missing_translation' in self.faults and lang == 'de' else w('delivery')
            return w('delivery_page'), f'<p>{note}</p><p><a href="/order">{w("order")}</a></p>', ''
        if path == '/order':
            date = DATES['en'] if 'wrong_date' in self.faults and lang == 'de' else DATES[lang]
            # navigator.userAgentData is Chromium's only: reading a field of it throws in Firefox and WebKit
            check = 'const brand = navigator.userAgentData.brands.length;' if 'engine_break' in self.faults else ''
            script = ('<script>document.getElementById("place").addEventListener("click", async () => {' + check +
                      'const name = document.getElementById("name").value;'
                      'const r = await fetch("/api/details", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name})});'
                      f'if (r.ok) document.getElementById("done").textContent = {json.dumps(w("placed"))};'
                      '});</script>')
            body = (f'<p>{w("date")}: <time>{date}</time></p><p><label for="name">{w("name")}</label><br><input id="name" name="name"></p>'
                    f'<p><button id="place" type="button">{w("place")}</button></p><p id="done" role="status"></p>')
            return w('order'), body, script
        return '', '', ''

    def _answer(self, handler: http.server.BaseHTTPRequestHandler, method: str) -> None:
        path = handler.path.split('?')[0]
        lang = self.lang_of(handler.headers.get('Accept-Language') or '')
        if method == 'POST' and path == '/api/details':
            length = int(handler.headers.get('Content-Length') or 0)
            self.orders.append(json.loads(handler.rfile.read(length) or b'{}'))
            return self._send(handler, 200, json.dumps({'ok': True, 'id': len(self.orders)}), 'application/json')
        title, body, script = self._body(path, lang)
        if not title:
            return self._send(handler, 404, 'Not found', 'text/plain')
        self._send(handler, 200, self._page(lang, title, body, script), 'text/html; charset=utf-8')

    @staticmethod
    def _send(handler: http.server.BaseHTTPRequestHandler, status: int, text: str, kind: str) -> None:
        data = text.encode('utf-8')
        handler.send_response(status)
        handler.send_header('Content-Type', kind)
        handler.send_header('Content-Length', str(len(data)))
        handler.send_header('Vary', 'Accept-Language')
        handler.end_headers()
        handler.wfile.write(data)
