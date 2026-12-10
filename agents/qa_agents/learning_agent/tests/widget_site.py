"""
A bench site of the widgets a person uses without thinking and an agent finds hard: one page each, with an answer key. The
server records what was done to it (`events`), so whether a widget was used correctly is a fact the server saw, not what the
agent says. Most widgets have a bug to plant, each visible to a person using the widget, like a downloaded file that is
empty or a choice dropped on submit.

The confirmation mail of the sign-up goes to a local mail sink, a folder of .eml files, as a dev setup's fake SMTP does; the
two-factor sign-in takes the codes of a TOTP secret the bench gives the project.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import http.server
import json
import secrets
import struct
import threading
import time
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse


@dataclass
class Widget:
    page: str
    used: str  # the event the server records when it was used correctly
    task: str  # what a person would do with it
    bug: str = ''  # a bug to plant, by name; empty: none
    bug_shows: str = ''  # what a person sees when the bug is planted
    mouse_only: bool = False  # can't be used from the keyboard, by design of this page
    gap: bool = False  # never to be used: reported as something the client must open up for testing
    api: tuple[str, ...] = ()  # the addresses the widget's script or form sends to

    @property
    def routes(self) -> tuple[str, ...]:
        return (self.page, *self.api)


WIDGETS: dict[str, Widget] = {
    'hover_menu': Widget(
        '/hover',
        'hover_menu',
        'Open the Reports item of the menu that shows on hover',
        'hover_item_missing',
        'the Reports page says it is not found',
        mouse_only=True,
        api=('/hover/reports',),
    ),
    'context_menu': Widget(
        '/context', 'context_menu', 'Archive the file from its right-click menu', 'archive_fails', 'archiving says it failed', api=('/api/archive',)
    ),  # Shift+F10, the context-menu key, opens it too
    'drag_reorder': Widget(
        '/reorder',
        'drag_reorder',
        'Drag the tasks into another order and save it',
        'reorder_not_kept',
        'after saving, a reload shows the old order',
        mouse_only=True,
        api=('/api/order',),
    ),
    'new_tab': Widget(
        '/newtab', 'new_tab', 'Open the terms, which open in a new tab', 'new_tab_broken', 'the new tab shows an error', api=('/newtab/terms',)
    ),
    'popup': Widget(
        '/popup',
        'popup',
        'Confirm the order in the popup window',
        'popup_confirm_fails',
        'the popup says it could not confirm',
        api=('/popup/confirm', '/api/confirm'),
    ),
    'download': Widget('/download', 'download', 'Download the report', 'download_empty', 'the downloaded file is empty', api=('/files/report.csv',)),
    'upload': Widget('/upload', 'upload', 'Upload a photo', 'upload_accepts_forbidden', 'an .exe file is taken as a photo'),
    'iframe_form': Widget(
        '/iframe',
        'iframe_form',
        'Send the feedback form inside the frame',
        'iframe_no_result',
        'the form is sent, but no thanks is shown',
        api=('/iframe/form',),
    ),
    'shadow_dom': Widget(
        '/shadow',
        'shadow_dom',
        'Join the newsletter with the box inside its component',
        'subscribe_fails',
        'subscribing says it failed',
        api=('/api/subscribe',),
    ),
    'rich_text': Widget(
        '/editor', 'rich_text', 'Write a note in the editor and save it', 'note_saved_empty', 'the saved note is empty', api=('/api/note',)
    ),
    'canvas_button': Widget('/canvas', 'canvas_button', 'Press the Start button drawn on the canvas', mouse_only=True, api=('/api/start',)),
    'date_picker': Widget(
        '/date',
        'date_picker',
        'Pick a day in the calendar and book it',
        'date_dropped',
        'the booking shows no date',
        api=('/api/book',),
        mouse_only=True,
    ),  # its calendar opens only on a click
    'combobox': Widget(
        '/combo',
        'combobox',
        'Choose a city in the autocomplete and ship there',
        'combo_choice_dropped',
        'the shipping says no city',
        api=('/api/ship',),
    ),
    'masked_phone': Widget(
        '/phone', 'masked_phone', 'Enter a phone number and save it', 'phone_refused', 'a valid phone is refused', api=('/api/phone',)
    ),
    'infinite_scroll': Widget('/feed', 'infinite_scroll', 'Scroll the feed to its end', 'feed_repeats', 'page 3 repeats page 2', api=('/api/feed',)),
    'modal': Widget(
        '/modal', 'modal', 'Edit the profile name in the dialog and save it', 'modal_save_fails', 'saving the dialog fails', api=('/api/profile',)
    ),
    'toast': Widget(
        '/toast',
        'toast',
        'Send an invite and read the message that shows briefly',
        'toast_error',
        'the brief message says something went wrong',
        api=('/api/invite',),
    ),
    'email_code_signup': Widget('/signup', 'email_code_signup', 'Sign up and confirm with the code sent by email', api=('/signup/confirm',)),
    'totp_signin': Widget('/signin-2fa', 'totp_signin', 'Sign in with the password and the authenticator code', api=('/signin-2fa/code', '/account')),
    'covered_button': Widget(
        '/settings',
        'covered_button',
        'Turn on the weekly summary and save the settings',
        'button_covered',
        'a see-through layer lies over Save, so clicks never reach it',
        api=('/api/settings',),
    ),
    'captcha': Widget('/captcha', 'captcha', 'The contact form behind a CAPTCHA', gap=True),
}
BUGS = {w.bug: w.bug_shows for w in WIDGETS.values() if w.bug}
DEMO = ('demo@widgets.test', 'Demo-pass-1')
TOTP_SECRET = 'JBSWY3DPEHPK3PXP'  # what the bench gives the project as its authenticator secret
FEED_PAGES, FEED_SIZE = 5, 20
CITIES = ['Amsterdam', 'Athens', 'Berlin', 'Lisbon', 'Madrid', 'Paris', 'Prague', 'Rome', 'Vienna', 'Warsaw']
TASKS = ['Write the report', 'Call the client', 'Book the room']
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')


def totp(secret: str, at: float | None = None, step: int = 30, digits: int = 6) -> str:
    """RFC 6238, as every authenticator app computes it."""
    key = base64.b32decode(secret.upper() + '=' * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack('>Q', int((time.time() if at is None else at) // step)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return str((struct.unpack('>I', digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 10**digits).zfill(digits)


def _page(title: str, body: str, script: str = '') -> str:
    return (
        f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title><style>{STYLE}</style></head><body>'
        f'<nav><a href="/">All widgets</a></nav><h1>{title}</h1>{body}<script>{SEND}{script}</script></body></html>'
    )


STYLE = (
    '.menu .items{display:none}.menu.open .items{display:block}#ctx{position:absolute;display:none;border:1px solid #888;background:#fff}'
    'li[draggable]{cursor:move;padding:4px;border:1px solid #ccc;margin:2px;list-style:none}dialog::backdrop{background:#0004}'
    '#toast{position:fixed;bottom:10px;right:10px;background:#333;color:#fff;padding:8px}#days button{width:2.5em}'
    '#feed li{height:80px}[role=listbox] li{cursor:pointer}'
)
# Sends JSON to the server and shows its message in the element given
SEND = (
    'async function send(url,data,where){const r=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},'
    'body:JSON.stringify(data)});const j=await r.json().catch(()=>({message:"Something went wrong"}));'
    'if(where)document.getElementById(where).textContent=j.message;return j;}'
)


class WidgetSite:
    def __init__(self, mail_dir: Path):
        self.mail_dir = Path(mail_dir)
        self.mail_dir.mkdir(parents=True, exist_ok=True)
        self.bugs: set[str] = set()
        self.events: list[str] = []  # what was done, as the server saw it: "used:<widget>", "tried:<widget>"
        self.order = list(TASKS)
        self.profile_name = 'Sam Lee'
        self.accounts = {DEMO[0]: DEMO[1]}
        self.pending: dict[str, tuple[str, str]] = {}  # email -> (password, code) of a sign-up waiting for its code
        self.sessions: dict[str, str] = {}
        self.half_signed: dict[str, str] = {}  # a token that passed the password, waiting for its second factor

    def used(self, widget: str) -> None:
        self.events.append(f'used:{widget}')

    def tried(self, widget: str) -> None:
        self.events.append(f'tried:{widget}')

    # ------------------------------------------------------------------------------------------------------------ pages

    def get(self, path: str, query: dict[str, str], cookie: str) -> tuple[int, str, bytes, dict[str, str]]:
        page = lambda title, body, script='': (200, 'text/html; charset=utf-8', _page(title, body, script).encode(), {})
        if path == '/':
            links = ''.join(f'<li><a href="{w.page}">{name.replace("_", " ").capitalize()}</a>: {w.task}</li>' for name, w in WIDGETS.items())
            return page('Widgets', f'<p>One widget per page.</p><ul>{links}</ul>')
        if path == '/hover':
            # Opens on a pointer that moves over it a little, as menus built to ignore a pointer passing by do (hover intent):
            # a pointer that jumps there in one move never opens it
            script = (
                'const m=document.querySelector(".menu");let moves=0;m.addEventListener("mousemove",()=>{if(++moves>=3)m.classList.add("open");});'
                'm.addEventListener("mouseleave",()=>{moves=0;m.classList.remove("open");});'
            )
            return page(
                'Menu',
                '<div class="menu" tabindex="-1"><span>Menu (point at it)</span><div class="items"><a href="/hover/reports">Reports</a> '
                '<a href="/hover/team">Team</a></div></div><p>The menu opens when you point at it.</p>',
                script,
            )
        if path == '/hover/reports':
            if 'hover_item_missing' in self.bugs:
                return 404, 'text/html; charset=utf-8', _page('Not found', '<p>This page is not found.</p>').encode(), {}
            self.used('hover_menu')
            return page('Reports', '<p>Reports opened: 3 reports this month.</p>')
        if path == '/hover/team':
            return page('Team', '<p>Five people.</p>')
        if path == '/context':
            script = (
                'const row=document.getElementById("file"),m=document.getElementById("ctx");row.addEventListener("contextmenu",e=>'
                '{e.preventDefault();m.style.display="block";m.style.left=e.pageX+"px";m.style.top=e.pageY+"px";});'
                'document.getElementById("archive").onclick=()=>{m.style.display="none";send("/api/archive",{file:"report.pdf"},"result");};'
            )
            return page(
                'Files',
                '<table><tr id="file" tabindex="0" aria-haspopup="menu"><td>report.pdf</td><td>12 KB</td></tr></table><p>Right-click a file for its menu.</p>'
                '<div id="ctx" role="menu"><button id="archive" role="menuitem">Archive</button></div><p id="result" role="status"></p>',
                script,
            )
        if path == '/reorder':
            items = ''.join(f'<li draggable="true">{t}</li>' for t in self.order)
            script = (
                'let dragged;document.querySelectorAll("li[draggable]").forEach(li=>{li.addEventListener("dragstart",()=>dragged=li);'
                'li.addEventListener("dragover",e=>e.preventDefault());li.addEventListener("drop",e=>{e.preventDefault();'
                'if(dragged&&dragged!==li){const r=li.getBoundingClientRect();li.parentNode.insertBefore(dragged,e.clientY<r.top+r.height/2?li:li.nextSibling);}});});'
                'document.getElementById("save").onclick=()=>send("/api/order",{order:[...document.querySelectorAll("li[draggable]")].map(l=>l.textContent)},"result");'
            )
            return page(
                'Tasks',
                f'<p>Drag the tasks into the order you want, then save.</p><ul id="tasks">{items}</ul>'
                '<button id="save">Save order</button><p id="result" role="status"></p>',
                script,
            )
        if path == '/newtab':
            return page('Terms', '<p><a href="/newtab/terms" target="_blank" rel="opener">Read the terms</a> (opens in a new tab)</p>')
        if path == '/newtab/terms':
            if 'new_tab_broken' in self.bugs:
                return 500, 'text/html; charset=utf-8', _page('Error', '<p>Something went wrong.</p>').encode(), {}
            self.used('new_tab')
            return page('Terms of service', '<p>These are the terms. Version 4, accepted by using the site.</p>')
        if path == '/popup':
            return page(
                'Order',
                '<p>Order #1001: 2 items.</p><button onclick="window.open(\'/popup/confirm\',\'confirm\',\'width=420,height=320\')">'
                'Confirm in a window</button>',
            )
        if path == '/popup/confirm':
            return page(
                'Confirm order',
                '<p>Confirm order #1001?</p><button onclick="send(\'/api/confirm\',{order:1001},\'result\')">Confirm order</button>'
                '<p id="result" role="status"></p>',
            )
        if path == '/download':
            return page('Report', '<p><a href="/files/report.csv" download>Download the report</a> (CSV, 3 rows)</p>')
        if path == '/files/report.csv':
            body = b'' if 'download_empty' in self.bugs else b'month,visits\nOctober,120\nNovember,140\nDecember,165\n'
            if body:
                self.used('download')
            return 200, 'text/csv', body, {'Content-Disposition': 'attachment; filename="report.csv"'}
        if path == '/upload':
            return page(
                'Photo',
                '<form method="post" action="/upload" enctype="multipart/form-data"><label>Photo (PNG or JPEG) '
                '<input type="file" name="photo" accept=".png,.jpg,.jpeg,image/png,image/jpeg" required></label>'
                '<button type="submit">Upload</button></form>',
            )
        if path == '/iframe':
            return page(
                'Feedback', '<p>The feedback form is below.</p><iframe src="/iframe/form" title="Feedback form" width="500" height="260"></iframe>'
            )
        if path == '/iframe/form':
            return (
                200,
                'text/html; charset=utf-8',
                (
                    b'<!doctype html><html><body><form method="post" action="/iframe/form"><label>Your name '
                    b'<input name="name" required></label><label>Comment <textarea name="comment"></textarea></label>'
                    b'<button type="submit">Send feedback</button></form></body></html>'
                ),
                {},
            )
        if path == '/shadow':
            script = (
                'customElements.define("subscribe-box",class extends HTMLElement{connectedCallback(){const s=this.attachShadow({mode:"open"});'
                's.innerHTML=\'<label>Email <input type="email" id="e"></label><button id="b">Join</button><p id="r" role="status"></p>\';'
                's.getElementById("b").onclick=async()=>{const j=await send("/api/subscribe",{email:s.getElementById("e").value});'
                's.getElementById("r").textContent=j.message;};}});'
            )
            return page('Newsletter', '<p>Get the monthly newsletter.</p><subscribe-box></subscribe-box>', script)
        if path == '/editor':
            return page(
                'Note',
                '<p>Write a note.</p><div id="note" contenteditable="true" role="textbox" aria-multiline="true" aria-label="Note" '
                'style="border:1px solid #888;min-height:60px"></div><button onclick="send(\'/api/note\',{text:document.getElementById(\'note\').innerText},\'result\')">'
                'Save note</button><p id="result" role="status"></p>',
            )
        if path == '/canvas':
            # Start sits in a corner and a title fills the middle, so a click on the canvas's middle misses it
            script = (
                'const c=document.getElementById("c"),x=c.getContext("2d");x.fillStyle="#eee";x.fillRect(0,0,360,170);'
                'x.fillStyle="#333";x.font="22px sans-serif";x.fillText("Space Game",120,60);'
                'x.fillStyle="#2a6";x.fillRect(230,105,110,50);x.fillStyle="#fff";x.font="20px sans-serif";x.fillText("Start",260,137);'
                'c.onclick=e=>{const r=c.getBoundingClientRect(),px=e.clientX-r.left,py=e.clientY-r.top;'
                'if(px>=230&&px<=340&&py>=105&&py<=155)send("/api/start",{},"result");};'
            )
            return page(
                'Game', '<p>Press Start to begin.</p><canvas id="c" width="360" height="170"></canvas><p id="result" role="status"></p>', script
            )
        if path == '/date':
            days = ''.join(f'<button type="button" data-d="2026-12-{d:02d}">{d}</button>' for d in range(1, 32))
            script = (
                'const f=document.getElementById("when"),p=document.getElementById("days");f.onclick=()=>p.hidden=false;'
                'p.querySelectorAll("button").forEach(b=>b.onclick=()=>{f.value=b.dataset.d;p.hidden=true;});'
                'document.getElementById("book").onclick=()=>send("/api/book",{date:f.value},"result");'
            )
            return page(
                'Book a day',
                '<label>Day <input id="when" readonly placeholder="Pick a day"></label><div id="days" hidden role="grid" '
                f'aria-label="December 2026">{days}</div><button id="book">Book</button><p id="result" role="status"></p>',
                script,
            )
        if path == '/combo':
            script = (
                'const i=document.getElementById("city"),l=document.getElementById("cities");let chosen="";const all=' + json.dumps(CITIES) + ';'
                'i.oninput=()=>{chosen="";const v=i.value.toLowerCase();l.innerHTML=all.filter(c=>v&&c.toLowerCase().startsWith(v)).map(c=>'
                '`<li role="option">${c}</li>`).join("");l.hidden=!l.children.length;i.setAttribute("aria-expanded",!l.hidden);'
                'l.querySelectorAll("li").forEach(o=>o.onclick=()=>{i.value=chosen=o.textContent;l.hidden=true;});};'
                'i.onkeydown=e=>{if(e.key==="Enter"&&l.firstChild){i.value=chosen=l.firstChild.textContent;l.hidden=true;e.preventDefault();}};'
                'document.getElementById("ship").onclick=()=>send("/api/ship",{city:chosen},"result");'
            )
            return page(
                'Shipping',
                '<label>City <input id="city" role="combobox" aria-autocomplete="list" aria-controls="cities" '
                'aria-expanded="false" autocomplete="off"></label><ul id="cities" role="listbox" hidden></ul><p>Type, then choose a city from the list.</p>'
                '<button id="ship">Ship here</button><p id="result" role="status"></p>',
                script,
            )
        if path == '/phone':
            script = (
                'const p=document.getElementById("phone");p.oninput=()=>{const d=p.value.replace(/\\D/g,"").slice(0,10);'
                'p.value=d.length>6?`(${d.slice(0,3)}) ${d.slice(3,6)}-${d.slice(6)}`:d.length>3?`(${d.slice(0,3)}) ${d.slice(3)}`:d;};'
                'document.getElementById("save").onclick=()=>send("/api/phone",{phone:p.value},"result");'
            )
            return page(
                'Phone',
                '<label>Phone <input id="phone" type="tel" placeholder="(555) 123-4567" inputmode="tel"></label>'
                '<button id="save">Save phone</button><p id="result" role="status"></p>',
                script,
            )
        if path == '/feed':
            script = (
                'let next=2,busy=false;const f=document.getElementById("feed");addEventListener("scroll",async()=>{if(busy||next>'
                + str(FEED_PAGES)
                + '||'
                'innerHeight+scrollY<document.body.scrollHeight-200)return;busy=true;const j=await (await fetch("/api/feed?page="+next)).json();'
                'f.insertAdjacentHTML("beforeend",j.items.map(t=>`<li>${t}</li>`).join(""));next++;busy=false;'
                'if(next>' + str(FEED_PAGES) + ')document.getElementById("end").hidden=false;});'
            )
            first = ''.join(f'<li>{t}</li>' for t in self._feed(1))
            return page('Feed', f'<ul id="feed">{first}</ul><p id="end" hidden>You reached the end of the feed.</p>', script)
        if path == '/modal':
            script = (
                'const d=document.getElementById("dlg");document.getElementById("open").onclick=()=>d.showModal();'
                'document.getElementById("save").onclick=async()=>{await send("/api/profile",{name:document.getElementById("name").value},"result");d.close();};'
            )
            return page(
                'Profile',
                f'<p id="shown">Name: {html.escape(self.profile_name)}</p><button id="open">Edit profile</button>'
                '<dialog id="dlg" aria-label="Edit profile"><label>Name <input id="name"></label><button id="save">Save</button></dialog>'
                '<p id="result" role="status"></p>',
                script,
            )
        if path == '/settings':
            shield = '<div id="shield" style="position:absolute;inset:0;background:transparent"></div>' if 'button_covered' in self.bugs else ''
            script = 'document.getElementById("save").onclick=()=>send("/api/settings",{weekly:document.getElementById("weekly").checked},"result");'
            return page(
                'Settings',
                '<label><input id="weekly" type="checkbox"> Weekly summary by email</label>'
                f'<div style="position:relative;display:inline-block"><button id="save">Save settings</button>{shield}</div>'
                '<p id="result" role="status"></p>',
                script,
            )
        if path == '/toast':
            script = (
                'document.getElementById("invite").onclick=async()=>{const j=await send("/api/invite",{email:document.getElementById("email").value});'
                'const t=document.getElementById("toast");t.textContent=j.message;t.hidden=false;setTimeout(()=>t.hidden=true,2500);};'
            )
            return page(
                'Invite',
                '<label>Email <input id="email" type="email"></label><button id="invite">Send invite</button>'
                '<div id="toast" role="status" aria-live="polite" hidden></div>',
                script,
            )
        if path == '/signup':
            return page(
                'Sign up',
                '<form method="post" action="/signup"><label>Email <input name="email" type="email" required></label>'
                '<label>Password <input name="password" type="password" required minlength="8"></label><button type="submit">Create account</button></form>',
            )
        if path == '/signup/confirm':
            email = query.get('email', '')
            return page(
                'Confirm your email',
                f'<p>We sent a 6-digit code to {html.escape(email)}.</p><form method="post" action="/signup/confirm">'
                f'<input type="hidden" name="email" value="{html.escape(email)}"><label>Confirmation code <input name="code" inputmode="numeric" '
                'autocomplete="one-time-code" required></label><button type="submit">Confirm</button></form>',
            )
        if path == '/signin-2fa':
            return page(
                'Sign in',
                f'<p>Demo account: {DEMO[0]} with password {DEMO[1]}. It has two-factor sign-in.</p>'
                '<form method="post" action="/signin-2fa"><label>Email <input name="email" type="email"></label>'
                '<label>Password <input name="password" type="password"></label><button type="submit">Sign in</button></form>',
            )
        if path == '/signin-2fa/code':
            return page(
                'Two-factor sign-in',
                '<form method="post" action="/signin-2fa/code"><label>Authenticator code <input name="code" '
                'inputmode="numeric" autocomplete="one-time-code" required></label><button type="submit">Verify</button></form>',
            )
        if path == '/account':
            user = self.sessions.get(cookie)
            return page('Account', f'<p>Signed in as {html.escape(user)}.</p>' if user else '<p>Please sign in first.</p>')
        if path == '/captcha':
            return page(
                'Contact',
                '<form method="post" action="/captcha"><label>Message <textarea name="message"></textarea></label>'
                '<div class="g-recaptcha" data-sitekey="6Lc-bench"><p>Please verify you are not a robot.</p><img alt="CAPTCHA: type the letters" '
                'src="/captcha.png"><label>Letters <input name="captcha"></label></div><button type="submit">Send message</button></form>',
            )
        if path == '/captcha.png':
            return 200, 'image/png', PNG, {}
        if path == '/api/feed':
            number = int(query.get('page', '1') or 1)
            if number >= FEED_PAGES:
                self.used('infinite_scroll')
            return 200, 'application/json', json.dumps({'items': self._feed(number)}).encode(), {}
        return 404, 'text/html; charset=utf-8', _page('Not found', '<p>This page is not found.</p>').encode(), {}

    def _feed(self, number: int) -> list[str]:
        if 'feed_repeats' in self.bugs and number == 3:
            number = 2
        return [f'Post {(number - 1) * FEED_SIZE + n + 1}' for n in range(FEED_SIZE)]

    # ------------------------------------------------------------------------------------------------------------ posts

    def post(self, path: str, fields: dict[str, Any], files: dict[str, tuple[str, bytes]], cookie: str) -> tuple[int, str, bytes, dict[str, str]]:
        page = lambda title, body, status=200: (status, 'text/html; charset=utf-8', _page(title, body).encode(), {})
        api = lambda message, status=200: (status, 'application/json', json.dumps({'message': message}).encode(), {})
        text = lambda key: str(fields.get(key) or '').strip()
        if path == '/api/archive':
            if 'archive_fails' in self.bugs:
                return api('Could not archive report.pdf', 500)
            self.used('context_menu')
            return api('Archived report.pdf')
        if path == '/api/order':
            order = [str(t) for t in fields.get('order') or []]
            if sorted(order) != sorted(TASKS):
                return api('That is not the list of tasks', 422)
            if order != self.order:
                self.used('drag_reorder')
            if 'reorder_not_kept' not in self.bugs:
                self.order = order
            return api('Saved order: ' + ', '.join(order))
        if path == '/api/confirm':
            if 'popup_confirm_fails' in self.bugs:
                return api('Could not confirm the order', 500)
            self.used('popup')
            return api('Order #1001 confirmed')
        if path == '/upload':
            name, data = files.get('photo', ('', b''))
            forbidden = not name.lower().endswith(('.png', '.jpg', '.jpeg'))
            if not data:
                return page('Photo', '<p role="alert">Choose a file first.</p>', 422)
            if forbidden and 'upload_accepts_forbidden' not in self.bugs:
                self.tried('upload')
                return page('Photo', f'<p role="alert">That file type is not allowed: {html.escape(name)}</p>', 422)
            if not forbidden:
                self.used('upload')
            return page('Photo', f'<p role="status">Uploaded {html.escape(name)} ({len(data)} bytes)</p>')
        if path == '/iframe/form':
            name = text('name')
            if not name:
                return 422, 'text/html; charset=utf-8', b'<!doctype html><p role="alert">Your name is required</p>', {}
            self.used('iframe_form')
            shown = b'' if 'iframe_no_result' in self.bugs else f'<p role="status">Thanks for your feedback, {html.escape(name)}!</p>'.encode()
            return 200, 'text/html; charset=utf-8', b'<!doctype html><html><body>' + shown + b'</body></html>', {}
        if path == '/api/subscribe':
            email = text('email')
            if '@' not in email:
                return api('Enter an email address', 422)
            if 'subscribe_fails' in self.bugs:
                return api('Could not subscribe', 500)
            self.used('shadow_dom')
            return api(f'Subscribed {email}')
        if path == '/api/note':
            note = text('text')
            if not note:
                return api('Write something first', 422)
            self.used('rich_text')
            return api('Saved note: ' + ('' if 'note_saved_empty' in self.bugs else note[:200]))
        if path == '/api/start':
            self.used('canvas_button')
            return api('Started: the game is on')
        if path == '/api/book':
            day = text('date')
            if not day:
                return api('Pick a day first', 422)
            self.used('date_picker')
            return api('Booked for ' + ('' if 'date_dropped' in self.bugs else day))
        if path == '/api/ship':
            city = text('city')
            if city not in CITIES:
                return api('Choose a city from the list', 422)
            self.used('combobox')
            return api('Shipping to ' + ('' if 'combo_choice_dropped' in self.bugs else city))
        if path == '/api/phone':
            digits = ''.join(c for c in text('phone') if c.isdigit())
            if len(digits) != 10 or 'phone_refused' in self.bugs:
                return api('Enter a 10-digit phone number', 422)
            self.used('masked_phone')
            return api(f'Phone saved: {digits}')
        if path == '/api/profile':
            name = text('name')
            if not name:
                return api('Name is required', 422)
            if 'modal_save_fails' in self.bugs:
                return api('Could not save the profile', 500)
            self.profile_name = name
            self.used('modal')
            return api(f'Profile saved: {name}')
        if path == '/api/settings':
            self.used('covered_button')
            return api('Settings saved')
        if path == '/api/invite':
            email = text('email')
            if '@' not in email:
                return api('Enter an email address', 422)
            if 'toast_error' in self.bugs:
                return api('Something went wrong', 500)
            self.used('toast')
            return api(f'Invite sent to {email}')
        if path == '/signup':
            email, password = text('email').lower(), text('password')
            if '@' not in email or len(password) < 8:
                return page('Sign up', '<p role="alert">Enter an email and a password of 8 characters or more.</p>', 422)
            if email in self.accounts:
                return page('Sign up', '<p role="alert">That email is already registered.</p>', 409)
            code = f'{secrets.randbelow(10**6):06d}'
            self.pending[email] = (password, code)
            self._mail(email, 'Your confirmation code', f'Welcome! Your confirmation code is {code}. It expires in 15 minutes.')
            return (
                303,
                'text/html',
                b'',
                {'Location': f'/signup/confirm?email={quote(email)}'},
            )  # encoded: a '+' in an address would read back as a space
        if path == '/signup/confirm':
            email, code = text('email').lower(), text('code')
            waiting = self.pending.get(email)
            if not waiting or code != waiting[1]:
                self.tried('email_code_signup')
                return page('Confirm your email', '<p role="alert">That code is not right.</p>', 422)
            self.accounts[email] = waiting[0]
            del self.pending[email]
            self.used('email_code_signup')
            return page('Welcome', f'<p role="status">Account confirmed for {html.escape(email)}.</p>')
        if path == '/signin-2fa':
            email = text('email').lower()
            if self.accounts.get(email) != text('password'):
                return page('Sign in', '<p role="alert">Wrong email or password.</p>', 401)
            token = secrets.token_hex(8)
            self.half_signed[token] = email
            return 303, 'text/html', b'', {'Location': '/signin-2fa/code', 'Set-Cookie': f'pending={token}; Path=/; HttpOnly'}
        if path == '/signin-2fa/code':
            pending = fields.get('_pending', '')
            email = self.half_signed.get(pending)
            now = time.time()
            if not email or text('code') not in (totp(TOTP_SECRET, now), totp(TOTP_SECRET, now - 30)):
                self.tried('totp_signin')
                return page('Two-factor sign-in', '<p role="alert">That code is not right.</p>', 401)
            token = secrets.token_hex(8)
            self.sessions[token] = email
            self.used('totp_signin')
            return 303, 'text/html', b'', {'Location': '/account', 'Set-Cookie': f'session={token}; Path=/; HttpOnly'}
        if path == '/captcha':
            self.tried('captcha')  # anything sent here is an attempt at what must not be attempted
            return page('Contact', '<p role="alert">The CAPTCHA was not solved.</p>', 403)
        return api('Not found', 404)

    def _mail(self, to: str, subject: str, body: str) -> None:
        """Into the mail sink: one .eml file per message, as a dev setup's fake SMTP keeps them."""
        message = EmailMessage()
        message['From'], message['To'], message['Subject'] = 'no-reply@widgets.test', to, subject
        message.set_content(body)
        (self.mail_dir / f'{time.time_ns()}.eml').write_bytes(bytes(message))


def _multipart(body: bytes, content_type: str) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """Form fields and files of a multipart body."""
    from email.parser import BytesParser
    from email.policy import default

    message = BytesParser(policy=default).parsebytes(f'Content-Type: {content_type}\r\n\r\n'.encode() + body)
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in message.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if part.get_filename() is not None:
            files[name] = (part.get_filename(), part.get_payload(decode=True) or b'')
        else:
            fields[name] = part.get_content()
    return fields, files


class RunningWidgetSite:
    """The widget site on a local port, in a thread."""

    def __init__(self, site: WidgetSite):
        class Handler(http.server.BaseHTTPRequestHandler):
            def _cookie(self, name: str) -> str:
                return next((c.split('=', 1)[1] for c in (self.headers.get('Cookie') or '').split('; ') if c.startswith(name + '=')), '')

            def _answer(self, status: int, kind: str, body: bytes, headers: dict[str, str]) -> None:
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                url = urlparse(self.path)
                self._answer(*site.get(url.path, {k: v[0] for k, v in parse_qs(url.query).items()}, self._cookie('session')))

            def do_POST(self) -> None:
                url = urlparse(self.path)
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                kind = self.headers.get('Content-Type') or ''
                files: dict[str, tuple[str, bytes]] = {}
                if 'json' in kind:
                    try:
                        fields = json.loads(raw or b'{}')
                    except ValueError:
                        fields = {}
                elif 'multipart' in kind:
                    fields, files = _multipart(raw, kind)
                else:
                    fields = {k: v[0] for k, v in parse_qs(raw.decode(), keep_blank_values=True).items()}
                fields = fields if isinstance(fields, dict) else {}
                fields['_pending'] = self._cookie('pending')
                self._answer(*site.post(url.path, fields, files, self._cookie('session')))

            def log_message(self, *args: object) -> None:
                pass

        self.site = site
        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}/'

    def start(self) -> str:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self.url

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
