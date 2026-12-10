"""
Web only: what the specialists read of a page in a browser. The accessibility facts (axe-core when a copy is kept locally, or
the same rules checked here), how the keyboard focus shows, Core Web Vitals and resource weight, the page's security surface,
and a screenshot with what changes on its own masked. WebDriver's audit methods run these; the judging is in
qa_agents/specialists and holds on any platform.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

AXE_FILE = Path(__file__).resolve().parents[2] / 'vendor' / 'axe' / 'axe.min.js'


def axe_source() -> str | None:
    """axe-core's script, if a copy is kept locally (QA_AXE_JS or agents/vendor/axe/axe.min.js). Never fetched at run time."""
    path = Path(os.environ.get('QA_AXE_JS') or AXE_FILE)
    try:
        return path.read_text(encoding='utf-8') if path.is_file() else None
    except OSError:
        return None


# WCAG 2.5.8 exempts a target whose size the browser sets and the author never changed, which axe still reports: such a
# control is measured beside a bare one of its kind, in a shadow root the page's styles can't reach, and dropped if alike
AXE_RUN_JS = """() => axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']}, resultTypes: ['violations']})
    .then(r => {
        const browserSized = target => {
            try {
                const e = typeof target === 'string' && document.querySelector(target);
                if (!e) return false;
                const host = document.createElement('div');
                host.style.cssText = 'position:absolute;left:-9999px;top:0';
                document.body.appendChild(host);
                const bare = document.createElement(e.tagName);
                if (e.hasAttribute('type')) bare.setAttribute('type', e.getAttribute('type'));
                host.attachShadow({mode: 'open'}).appendChild(bare);
                const a = e.getBoundingClientRect(), b = bare.getBoundingClientRect();
                host.remove();
                return Math.abs(a.width - b.width) <= 1 && Math.abs(a.height - b.height) <= 1;
            } catch (err) { return false; }
        };
        const found = r.violations.map(v => v.id !== 'target-size' ? v : {...v, nodes: v.nodes.filter(n => !(n.target.length === 1 && browserSized(n.target[0])))});
        return JSON.stringify(found.filter(v => v.nodes.length).map(v => ({id: v.id, impact: v.impact, tags: v.tags, help: v.help,
            nodes: v.nodes.slice(0, 5).map(n => ({target: n.target.map(String), summary: (n.failureSummary || '').slice(0, 200)}))})));
    })"""

# A page for a person: HTML with something in it. XML a server sent with no type is read by the browser as HTML made only of
# elements HTML doesn't know (wsdl:definitions, a WADL's resources), so that is no page either
SHOWN_PAGE_JS = """() => { if (!/html/i.test(document.contentType) || !document.body) return false;
    const all = [...document.body.querySelectorAll('*')];
    if (!all.length) return document.body.innerText.trim() !== '';
    return !all.every(e => e instanceof HTMLUnknownElement); }"""

STRICTER = ('label',)  # axe takes a placeholder for a field's label; one that vanishes on typing is no label (WCAG 3.3.2)


def with_stricter(axe: list[dict[str, Any]], own: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """axe's violations, and the own checks' for the rules read more strictly, on elements axe did not already report."""
    seen = {(v['id'], t) for v in axe for n in v.get('nodes', []) for t in n.get('target', [])}
    extra = []
    for v in own:
        if v.get('id') in STRICTER:
            nodes = [n for n in v.get('nodes', []) if not any((v['id'], t) in seen for t in n.get('target', []))]
            if nodes:
                extra.append({**v, 'nodes': nodes})
    return [*axe, *extra]


# The rules axe would check, by axe's ids, for when there is no axe: what code can decide from the page
OWN_RULES_JS = r"""() => {
    const out = {};
    const add = (id, e) => { (out[id] = out[id] || []).push({target: [where(e)]}); };
    const where = e => e ? (e.id ? '#' + e.id : e.tagName.toLowerCase() + (e.name ? `[name=${e.name}]` : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/)[0] : '')) : 'html';
    const shown = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
    const all = s => [...document.querySelectorAll(s)].filter(shown);
    const byIds = ids => (ids || '').split(/\s+/).map(i => (document.getElementById(i) || {}).textContent || '').join(' ').trim();
    const name = e => (e.getAttribute('aria-label') || byIds(e.getAttribute('aria-labelledby')) || e.innerText || e.value || e.title || '').trim()
        || (e.querySelector('img[alt]:not([alt=""]),svg title') ? 'x' : '');
    for (const e of all('img')) if (!e.hasAttribute('alt') && e.getAttribute('role') !== 'presentation' && !e.getAttribute('aria-label')) add('image-alt', e);
    for (const e of all('input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]),select,textarea'))
        if (!(e.labels && e.labels.length) && !e.getAttribute('aria-label') && !byIds(e.getAttribute('aria-labelledby')) && !e.title) add('label', e);
    for (const e of all('button,[role=button],input[type=submit],input[type=button]')) if (!name(e)) add('button-name', e);
    for (const e of all('a[href]')) if (!name(e)) add('link-name', e);
    if (!document.documentElement.getAttribute('lang')) add('html-has-lang', document.documentElement);
    if (!document.title.trim()) add('document-title', document.documentElement);
    for (const e of all('[tabindex]')) if (+e.getAttribute('tabindex') > 0) add('tabindex', e);
    if (!document.querySelector('main,[role=main]')) add('landmark-one-main', document.documentElement);
    let level = 0;
    for (const h of all('h1,h2,h3,h4,h5,h6')) { const n = +h.tagName[1]; if (level && n > level + 1) add('heading-order', h); level = n; }
    const rgb = t => (t.match(/[\d.]+/g) || []).map(Number);
    const lum = c => { const f = v => (v /= 255) <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
    const behind = e => { for (let n = e; n; n = n.parentElement) { const s = getComputedStyle(n); if (s.backgroundImage !== 'none') return null;
        const c = rgb(s.backgroundColor); if (c.length >= 3 && (c.length < 4 || c[3] > 0.5)) return c; } return [255, 255, 255]; };
    for (const e of [...document.querySelectorAll('p,span,a,button,label,li,td,th,h1,h2,h3,h4,h5,h6,div')].slice(0, 600)) {
        if (!shown(e) || ![...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) continue;
        const s = getComputedStyle(e), front = rgb(s.color), back = behind(e);
        if (!back || front.length < 3 || (front.length === 4 && front[3] < 0.5)) continue;
        const [a, b] = [lum(front), lum(back)].sort((x, y) => y - x), size = parseFloat(s.fontSize);
        if ((a + 0.05) / (b + 0.05) < ((size >= 24 || (size >= 18.66 && +s.fontWeight >= 700)) ? 3 : 4.5)) add('color-contrast', e);
    }
    return JSON.stringify(Object.entries(out).map(([id, nodes]) => ({id, nodes: nodes.slice(0, 5), count: nodes.length})));
}"""

# The focused element's look, to compare with how it looks without the focus
# How the focused control looks, then the same control without focus. Transitions are cut for each reading, so the style
# read is where the change ends, not a frame of a fade (a focus ring that fades in or out was once read as no ring at all).
# Focus that went into a frame or a component's own shadow tree is drawn in there, so the host is not judged ('inside')
_LOOK = """const look = e => { const was = e.style.transition; e.style.transition = 'none'; const s = getComputedStyle(e);
        const out = [s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0 ? s.outlineStyle + s.outlineWidth + s.outlineColor : '', s.boxShadow, s.borderColor, s.backgroundColor, s.color, s.textDecorationLine].join('|');
        e.style.transition = was; return out; };"""
FOCUS_LOOK_JS = """() => { const e = document.activeElement; if (!e || e === document.body) return null; """ + _LOOK + """
    const box = e.getBoundingClientRect();  // where it is tells two links of the same tag apart
    const inside = /^(IFRAME|FRAME|OBJECT|EMBED)$/.test(e.tagName) || !!e.shadowRoot || e.tagName.includes('-');
    return JSON.stringify({where: (e.id ? '#' + e.id : e.tagName.toLowerCase() + (e.name ? `[name=${e.name}]` : '')) + `@${Math.round(box.left + scrollX)},${Math.round(box.top + scrollY)}`, name: (e.innerText || e.getAttribute('aria-label') || e.name || '').trim().slice(0, 60),
        inside, look: look(e)}); }"""
# A script may restyle on blur a moment later (Vue and React set a focus class on their next tick), so the plain look waits for it
# Written as () => a promise: the main web driver takes only a plain arrow, and awaits what it returns
UNFOCUSED_LOOK_JS = """() => new Promise(done => { const e = document.activeElement; if (!e || e === document.body) return done(null); """ + _LOOK + """
    const was = e.style.transition; e.style.transition = 'none'; e.blur();
    setTimeout(() => { const plain = look(e); e.style.transition = was; done(plain); }, 80); })"""  # Chrome's next Tab starts from the blurred element, so the walk goes on

# Core Web Vitals and weight of the open page, read once it has loaded: largest paint, layout shift, the slowest interaction
# (one key press the driver made, as INP needs an interaction), first byte, and what was transferred
VITALS_JS = r"""() => new Promise(resolve => {
    let lcp = 0, cls = 0, inp = 0;
    const watch = (type, take, extra) => { try { new PerformanceObserver(l => l.getEntries().forEach(take)).observe(Object.assign({type, buffered: true}, extra || {})); } catch (e) {} };
    watch('largest-contentful-paint', e => { lcp = Math.max(lcp, e.renderTime || e.loadTime || e.startTime); });
    watch('layout-shift', e => { if (!e.hadRecentInput) cls += e.value; });
    watch('event', e => { if (e.interactionId) inp = Math.max(inp, e.duration); }, {durationThreshold: 16});
    setTimeout(() => {
        const nav = performance.getEntriesByType('navigation')[0];
        const bytes = [nav, ...performance.getEntriesByType('resource')].filter(Boolean).reduce((sum, r) => sum + (r.transferSize || r.encodedBodySize || 0), 0);
        resolve(JSON.stringify({lcp: Math.round(lcp), cls: Math.round(cls * 1000) / 1000, inp: Math.round(inp),
            ttfb: nav ? Math.round(nav.responseStart) : null, weight_kb: Math.round(bytes / 1024),
            requests: performance.getEntriesByType('resource').length + 1}));
    }, 400);
})"""

# What changes on its own and so is masked in a visual comparison: times and dates, frames (ads), video, live regions, and
# anything the site marks with data-qa-mask. Boxes in screenshot pixels, of what shows in the viewport
# Pictures the page shows that did not load: finished loading with no size. A lazy picture not yet reached is not finished, so
# it is left alone; an SVG may have no size of its own, so it is too. Each once, by its address.
BROKEN_IMAGES_JS = r"""() => {
    const seen = new Set(), out = [];
    for (const e of document.images) {
        const src = e.currentSrc || e.getAttribute('src') || '';
        if (!src || seen.has(src) || !e.complete || e.naturalWidth > 0 || /\.svg(\?|#|$)|^data:image\/svg/i.test(src)) continue;
        if (!e.getClientRects().length || getComputedStyle(e).visibility === 'hidden') continue;  // only what a person would see
        seen.add(src);
        out.push({src: src.slice(0, 300), alt: (e.getAttribute('alt') || '').slice(0, 80)});
    }
    return JSON.stringify(out);
}"""


MASKS_JS = r"""() => {
    const dated = /\b\d{1,2}:\d{2}(:\d{2})?\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\/\d{1,2}\/\d{2,4}\b/;
    const out = [], ratio = devicePixelRatio || 1;
    const box = e => { const r = e.getBoundingClientRect(); if (r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight)
        out.push([r.left, r.top, r.right, r.bottom].map(v => Math.round(v * ratio))); };
    document.querySelectorAll('time,iframe,video,[aria-live],[data-qa-mask],marquee').forEach(box);
    for (const e of document.querySelectorAll('body *')) {
        const own = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' ');
        if (dated.test(own)) box(e);
    }
    return JSON.stringify(out);
}"""

# The page's security surface, read without sending anything a visitor wouldn't: the headers of the page itself (fetched again,
# the same GET), its markup, its same-site scripts, what an https page loads over http, and its same-site links with a query
SECURITY_JS = r"""(async () => {
    const same = u => { try { return new URL(u, location.href).origin === location.origin; } catch (e) { return false; } };
    let headers = {}, status = 0;
    try { const r = await fetch(location.href, {credentials: 'include', redirect: 'manual'}); status = r.status; r.headers.forEach((v, k) => { headers[k] = v; }); } catch (e) {}
    const scripts = [];
    for (const s of [...document.scripts].filter(s => s.src && same(s.src)).slice(0, 6)) {
        try { scripts.push({url: s.src, text: (await (await fetch(s.src, {credentials: 'include'})).text()).slice(0, 400000)}); } catch (e) {}
    }
    const insecure = location.protocol === 'https:' ? performance.getEntriesByType('resource').map(r => r.name).filter(n => n.startsWith('http:')).slice(0, 5) : [];
    const links = [...new Set([...document.querySelectorAll('a[href]')].map(a => a.href).filter(h => same(h) && new URL(h).search))].slice(0, 15);
    // The fields a visitor sends in an address: those of forms sent with GET, and the query of same-site links
    const fields = [];
    for (const f of document.querySelectorAll('form')) {
        if ((f.method || 'get').toLowerCase() !== 'get' || !same(f.action || location.href)) continue;
        for (const e of f.querySelectorAll('input[name]:not([type=hidden]):not([type=submit]):not([type=checkbox]):not([type=radio]):not([type=password]),textarea[name]'))
            fields.push([new URL(f.action || location.href, location.href).href.split('?')[0], e.name]);
    }
    for (const l of links) for (const k of new URL(l).searchParams.keys()) fields.push([l, k]);
    return JSON.stringify({url: location.href, https: location.protocol === 'https:', status, headers, html: document.documentElement.outerHTML.slice(0, 400000),
        text: document.body ? document.body.innerText.slice(0, 50000) : '', scripts, insecure, links, query_fields: fields.slice(0, 20)});
})"""
# A same-site link's answer, as a visitor clicking it would get it: its status and text, to look for a stack trace
LINK_TEXT_JS = """(async url => { try { const r = await fetch(url, {credentials: 'include', redirect: 'manual'}); return JSON.stringify({url, status: r.status, text: (await r.text()).slice(0, 50000)}); }
    catch (e) { return JSON.stringify({url, status: 0, text: ''}); } })"""
