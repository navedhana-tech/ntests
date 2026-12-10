"""
Web only: what the specialists read of a page in a browser. The accessibility facts (axe-core when a copy is kept locally, or
the same rules checked here), how the keyboard focus shows, Core Web Vitals and resource weight, the page's security surface,
and a screenshot with what changes on its own masked. WebDriver's audit methods run these; the judging is in
qa_agents/specialists and holds on any platform.
"""

from __future__ import annotations

import os
from pathlib import Path

AXE_FILE = Path(__file__).resolve().parents[2] / 'vendor' / 'axe' / 'axe.min.js'


def axe_source() -> str | None:
    """axe-core's script, if a copy is kept locally (QA_AXE_JS or agents/vendor/axe/axe.min.js). Never fetched at run time."""
    path = Path(os.environ.get('QA_AXE_JS') or AXE_FILE)
    try:
        return path.read_text(encoding='utf-8') if path.is_file() else None
    except OSError:
        return None


AXE_RUN_JS = """() => axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']}, resultTypes: ['violations']})
    .then(r => JSON.stringify(r.violations.map(v => ({id: v.id, impact: v.impact, tags: v.tags, help: v.help,
        nodes: v.nodes.slice(0, 5).map(n => ({target: n.target.map(String), summary: (n.failureSummary || '').slice(0, 200)}))}))))"""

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
FOCUS_LOOK_JS = """() => { const e = document.activeElement; if (!e || e === document.body) return null; const s = getComputedStyle(e);
    const box = e.getBoundingClientRect();  // where it is tells two links of the same tag apart
    return JSON.stringify({where: (e.id ? '#' + e.id : e.tagName.toLowerCase() + (e.name ? `[name=${e.name}]` : '')) + `@${Math.round(box.left + scrollX)},${Math.round(box.top + scrollY)}`, name: (e.innerText || e.getAttribute('aria-label') || e.name || '').trim().slice(0, 60),
        look: [s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0 ? s.outlineStyle + s.outlineWidth + s.outlineColor : '', s.boxShadow, s.borderColor, s.backgroundColor, s.color, s.textDecorationLine].join('|')}); }"""
UNFOCUSED_LOOK_JS = """() => { const e = document.activeElement; if (!e || e === document.body) return null; e.blur(); const s = getComputedStyle(e);
    const look = [s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0 ? s.outlineStyle + s.outlineWidth + s.outlineColor : '', s.boxShadow, s.borderColor, s.backgroundColor, s.color, s.textDecorationLine].join('|');
    return look; }"""  # Chrome's next Tab starts from the blurred element, so the walk goes on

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
