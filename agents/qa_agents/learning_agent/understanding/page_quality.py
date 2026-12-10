"""
What a page is like to use, beyond whether its controls work: accessibility, speed, and whether it looks different than on the
last visit. Checked once per kind of page per visit, from the page's structure and the browser's own timings, so in any
language and with no LLM. Each becomes a finding in the app (backend/ntests/findings.py).

Accessibility rules are WCAG's most common failures that code can decide: an image with no alt, a field with no label, a
button or link with no name, no page language, duplicate ids, a forced tab order, and text whose contrast with what is behind
it is under 4.5:1 (3:1 for large text). Speed is the browser's navigation timing and its largest paint and layout shift,
judged by Google's "poor" lines. A look that changed is the share of a small greyscale screenshot that differs.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
from pathlib import Path
from typing import Any

from qa_agents.knowledge.memory_graph import page_type_of

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS page_quality (
    website TEXT, page TEXT, run INTEGER, issues TEXT DEFAULT '[]', speed TEXT DEFAULT '{}', looks_changed REAL,
    PRIMARY KEY (website, page, run)
);
"""
# Google's "poor" lines for Core Web Vitals and server response
SLOW = {'lcp_ms': 4000, 'cls': 0.25, 'ttfb_ms': 1800}
LOOKS_CHANGED = 0.25  # share of the page's picture that differs, beyond which it is worth a look
PICTURE_WIDTH = 160  # px: small enough that a moved pixel or a new font hint doesn't count

QUALITY_JS = r"""() => new Promise(resolve => {
    const found = [];
    const add = (rule, severity, example, count) => found.push({rule, severity, example: String(example || '').slice(0, 120), count});
    const shown = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
    const all = (selector, test) => [...document.querySelectorAll(selector)].filter(e => shown(e) && test(e));
    const labelled = id => (id || '').split(/\s+/).map(i => (document.getElementById(i) || {}).innerText || '').join(' ').trim();
    const name = e => (e.getAttribute('aria-label') || labelled(e.getAttribute('aria-labelledby')) || e.innerText || e.value || e.title || '').trim();
    const images = all('img', e => !e.hasAttribute('alt') && e.getAttribute('role') !== 'presentation');
    if (images.length) add('image_without_alt', 'medium', images[0].getAttribute('src'), images.length);
    const fields = all('input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]),select,textarea',
        e => !(e.labels && e.labels.length) && !e.getAttribute('aria-label') && !labelled(e.getAttribute('aria-labelledby')) && !e.title);
    if (fields.length) add('field_without_label', 'medium', fields[0].name || fields[0].id || fields[0].placeholder || fields[0].type, fields.length);
    const nameless = all('button,a[href],[role=button],[role=link]', e => !name(e) && !e.querySelector('img[alt]:not([alt=""]),svg title,[aria-label]'));
    if (nameless.length) add('control_without_name', 'medium', nameless[0].outerHTML.slice(0, 100), nameless.length);
    if (!document.documentElement.getAttribute('lang')) add('page_without_language', 'low', document.title, 1);
    const ids = {};
    for (const e of document.querySelectorAll('[id]')) ids[e.id] = (ids[e.id] || 0) + 1;
    const twice = Object.keys(ids).filter(id => ids[id] > 1);
    if (twice.length) add('duplicate_id', 'low', twice[0], twice.length);
    const forced = all('[tabindex]', e => +e.getAttribute('tabindex') > 0);
    if (forced.length) add('tab_order_forced', 'low', forced[0].outerHTML.slice(0, 100), forced.length);
    const rgb = text => (text.match(/[\d.]+/g) || []).map(Number);
    const luminance = c => { const f = v => (v /= 255) <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
    const behind = e => {
        for (let n = e; n; n = n.parentElement) {
            const style = getComputedStyle(n);
            if (style.backgroundImage !== 'none') return null;  // a picture behind the text: its contrast can't be read from colours
            const c = rgb(style.backgroundColor);
            if (c.length >= 3 && (c.length < 4 || c[3] > 0.5)) return c;
        }
        return [255, 255, 255];
    };
    let low = 0, example = '';
    for (const e of [...document.querySelectorAll('p,span,a,button,label,li,td,th,h1,h2,h3,h4,h5,h6,div')].slice(0, 400)) {
        if (!shown(e) || ![...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) continue;
        const style = getComputedStyle(e), front = rgb(style.color), back = behind(e);
        if (!back || front.length < 3 || (front.length === 4 && front[3] < 0.5)) continue;
        const [light, dark] = [luminance(front), luminance(back)].sort((a, b) => b - a);
        const ratio = (light + 0.05) / (dark + 0.05), size = parseFloat(style.fontSize);
        const large = size >= 24 || (size >= 18.66 && +style.fontWeight >= 700);
        if (ratio < (large ? 3 : 4.5)) { low++; example = example || `${e.innerText.trim().slice(0, 60)} (${ratio.toFixed(1)}:1)`; }
    }
    if (low) add('low_contrast_text', 'medium', example, low);
    const nav = performance.getEntriesByType('navigation')[0];
    const speed = nav ? {ttfb_ms: Math.round(nav.responseStart - nav.requestStart), load_ms: Math.round(nav.loadEventEnd || nav.domContentLoadedEventEnd)} : {};
    let lcp = 0, cls = 0;
    try { new PerformanceObserver(l => { for (const e of l.getEntries()) lcp = Math.max(lcp, e.startTime); }).observe({type: 'largest-contentful-paint', buffered: true}); } catch (e) {}
    try { new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) cls += e.value; }).observe({type: 'layout-shift', buffered: true}); } catch (e) {}
    setTimeout(() => resolve(JSON.stringify({issues: found, speed: Object.assign(speed, {lcp_ms: Math.round(lcp), cls: Math.round(cls * 1000) / 1000})})), 200);
})"""


def picture_difference(before_png: bytes, after_png: bytes) -> float:
    """Share of a small greyscale version of two screenshots that differs clearly, 0 to 1."""
    from PIL import Image, ImageChops

    small = []
    for png in (before_png, after_png):
        image = Image.open(io.BytesIO(png)).convert('L')
        small.append(image.resize((PICTURE_WIDTH, max(1, round(image.height * PICTURE_WIDTH / image.width)))))
    height = min(small[0].height, small[1].height)
    a, b = (s.crop((0, 0, PICTURE_WIDTH, height)) for s in small)
    changed = ImageChops.difference(a, b).point(lambda value: 255 if value > 40 else 0).histogram()[255]  # pyright: ignore[reportOperatorIssue]
    return round(changed / (PICTURE_WIDTH * height), 3)


def slow_parts(speed: dict[str, Any]) -> list[str]:
    return [f'{key} {speed[key]}' for key, line in SLOW.items() if isinstance(speed.get(key), (int, float)) and speed[key] > line]


class PageQuality:
    def __init__(self, memory: Any, pictures_dir: Path | None = None):
        self.memory = memory
        self.db = memory.db
        self.db.executescript(SCHEMA)
        self.pictures = Path(pictures_dir) if pictures_dir else Path(memory.path).parent / 'agent_files' / 'pictures'

    def checked_this_visit(self, url: str) -> bool:
        return self.db.execute('SELECT 1 FROM page_quality WHERE website = ? AND page = ? AND run = ?', (self.memory.website, page_type_of(url), self.memory.run)).fetchone() is not None

    async def check(self, browser: Any, url: str) -> dict[str, Any] | None:
        """Runs the checks on the page now open, once per kind of page per visit. Never stops a visit."""
        if self.checked_this_visit(url) or not hasattr(browser, 'page_quality'):
            return None
        page = page_type_of(url)
        try:
            found = await browser.page_quality()
        except Exception:
            return None
        looks_changed = None
        try:
            picture = await browser.screenshot()
            if picture:
                png = base64.b64decode(picture) if isinstance(picture, str) else picture
                self.pictures.mkdir(parents=True, exist_ok=True)
                path = self.pictures / ((re.sub(r'[^\w.-]+', '_', page).strip('_')[:80] or 'home') + '.png')
                if path.is_file():
                    looks_changed = picture_difference(path.read_bytes(), png)
                path.write_bytes(png)
        except Exception as error:  # a page with no picture still has its other checks
            logger.debug('No picture of %s: %s', page, error)
        self.db.execute('INSERT OR REPLACE INTO page_quality VALUES (?, ?, ?, ?, ?, ?)',
                        (self.memory.website, page, self.memory.run, json.dumps(found.get('issues') or []), json.dumps(found.get('speed') or {}), looks_changed))
        self.db.commit()
        return {**found, 'looks_changed': looks_changed}

    def add_issue(self, url: str, issue: dict[str, Any]) -> None:
        """An issue found by using the page, not by reading it, like a control the keyboard can't reach: added to this visit's
        check of that kind of page."""
        page = page_type_of(url)
        row = self.db.execute('SELECT issues FROM page_quality WHERE website = ? AND page = ? AND run = ?', (self.memory.website, page, self.memory.run)).fetchone()
        issues = json.loads(row['issues']) if row else []
        if issue in issues:
            return
        if row:
            self.db.execute('UPDATE page_quality SET issues = ? WHERE website = ? AND page = ? AND run = ?', (json.dumps([*issues, issue]), self.memory.website, page, self.memory.run))
        else:
            self.db.execute('INSERT INTO page_quality VALUES (?, ?, ?, ?, ?, ?)', (self.memory.website, page, self.memory.run, json.dumps([issue]), '{}', None))
        self.db.commit()

    def latest(self) -> list[dict[str, Any]]:
        """Each page's last check."""
        rows = self.db.execute(
            'SELECT page, run, issues, speed, looks_changed FROM page_quality q WHERE website = ? AND run = (SELECT MAX(run) FROM page_quality WHERE website = q.website AND page = q.page) ORDER BY page',
            (self.memory.website,),
        ).fetchall()
        return [
            {
                'page': r['page'],
                'run': r['run'],
                'issues': self._with_found_by_use(r['page'], json.loads(r['issues'])),
                'speed': json.loads(r['speed']),
                'slow': slow_parts(json.loads(r['speed'])),
                'looks_changed': r['looks_changed'],
            }
            for r in rows
        ]

    def _with_found_by_use(self, page: str, issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """What using the page found, like a control the keyboard can't reach, stands until the page is used that way again: a
        later visit that only read the page, or used it with a mouse, says nothing about it."""
        by_use = lambda found: [i for i in found if str(i.get('rule', '')).startswith('keyboard')]
        if by_use(issues):
            return issues
        for row in self.db.execute('SELECT issues FROM page_quality WHERE website = ? AND page = ? ORDER BY run DESC', (self.memory.website, page)):
            if earlier := by_use(json.loads(row['issues'])):
                return [*issues, *earlier]
        return issues
