"""
Read-only access to the live page over CDP, for the two things exploration needs from it
beyond Browser Use's own state summary: checking locators and collecting test evidence.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

# ponytail: approximates Playwright's matching (role and name rules are simplified). Good enough
# to reject wrong locators here; running the generated tests is the real check.
_FIND_JS = r"""(kind, val, name) => {
    const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
    const visible = e => {
        const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
    };
    const labels = e => {
        const out = [e.getAttribute('aria-label')];
        const by = e.getAttribute('aria-labelledby');
        if (by) by.split(' ').forEach(id => out.push((document.getElementById(id) || {}).textContent));
        Array.from(e.labels || []).forEach(l => out.push(l.textContent));
        return out.map(norm).filter(Boolean);
    };
    const roleOf = e => {
        const explicit = e.getAttribute('role');
        if (explicit) return explicit.toLowerCase();
        const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || 'text').toLowerCase();
        if (tag === 'a') return e.hasAttribute('href') ? 'link' : '';
        if (tag === 'button') return 'button';
        if (tag === 'select') return e.multiple ? 'listbox' : 'combobox';
        if (tag === 'textarea') return 'textbox';
        if (tag === 'input') {
            if (['button', 'submit', 'reset', 'image'].includes(type)) return 'button';
            if (['checkbox', 'radio'].includes(type)) return type;
            if (type === 'search') return 'searchbox';
            if (type === 'number') return 'spinbutton';
            return type === 'hidden' ? '' : 'textbox';
        }
        return '';
    };
    const nameOf = e => [
        ...labels(e), norm(e.innerText), norm(e.value), norm(e.getAttribute('placeholder')),
        norm(e.getAttribute('title')), norm(e.getAttribute('alt')),
    ].filter(Boolean)[0] || '';
    const all = sel => Array.from(document.querySelectorAll(sel));
    if (kind === 'css') return all(val);
    if (kind === 'xpath') {
        const r = document.evaluate(val, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        return Array.from({ length: r.snapshotLength }, (_, i) => r.snapshotItem(i));
    }
    if (kind === 'test_id') return all('[data-testid]').filter(e => e.getAttribute('data-testid') === val);
    if (kind === 'placeholder') return all('[placeholder]').filter(e => norm(e.getAttribute('placeholder')).includes(norm(val)));
    if (kind === 'label') return all('input,select,textarea,button,[aria-label],[aria-labelledby]').filter(e => labels(e).some(l => l.includes(norm(val))));
    if (kind === 'role') return all('*').filter(e => roleOf(e) === val && visible(e) && (!name || nameOf(e).includes(norm(name))));
    return [];
}"""


class _LiveLocator:
    """The part of Playwright's Locator interface that RuntimeLocatorValidator uses."""

    def __init__(self, page: Any, kind: str, value: str, name: str | None = None):
        self._page = page
        self._call = f'({_FIND_JS})({json.dumps(kind)}, {json.dumps(value)}, {json.dumps(name)})'

    @property
    def first(self) -> _LiveLocator:
        return self

    async def count(self) -> int:
        return int(await self._page.evaluate(f'() => {self._call}.length'))

    async def evaluate(self, function_source: str) -> dict[str, Any]:
        result = await self._page.evaluate(f'() => ({function_source})({self._call}[0])')
        return json.loads(result) if result else {}


class LivePageLocators:
    """Lets RuntimeLocatorValidator, which expects a Playwright page, run on a Browser Use page."""

    def __init__(self, page: Any, current_url: str):
        self._page = page
        self._url = current_url

    def url(self) -> str:
        return self._url

    def get_by_test_id(self, value: str) -> _LiveLocator:
        return _LiveLocator(self._page, 'test_id', value)

    def get_by_label(self, value: str) -> _LiveLocator:
        return _LiveLocator(self._page, 'label', value)

    def get_by_placeholder(self, value: str) -> _LiveLocator:
        return _LiveLocator(self._page, 'placeholder', value)

    def get_by_role(self, role: str, name: str | None = None) -> _LiveLocator:
        return _LiveLocator(self._page, 'role', role.removeprefix('role='), name)

    def locator(self, selector: str) -> _LiveLocator:
        if selector.startswith('xpath='):
            # Browser Use reports xpaths relative to the document, without the leading slash
            return _LiveLocator(self._page, 'xpath', '/' + selector.removeprefix('xpath=').lstrip('/'))
        return _LiveLocator(self._page, 'css', selector)


# Collects errors from the moment each document starts, since they cannot be read afterwards.
ERROR_CAPTURE_SCRIPT = r"""(() => {
    if (window.__explorationErrors) return;
    const errors = window.__explorationErrors = [];
    const add = text => { if (errors.length < 50) errors.push(String(text).slice(0, 500)); };
    const consoleError = console.error;
    console.error = (...args) => { add('console.error: ' + args.join(' ')); consoleError.apply(console, args); };
    window.addEventListener('error', e => add('Uncaught error: ' + e.message));
    window.addEventListener('unhandledrejection', e => add('Unhandled rejection: ' + e.reason));
})();"""

_EVIDENCE_JS = r"""() => {
    const clean = url => (url || '').split('?')[0];
    const field = e => ({
        tag: e.tagName.toLowerCase(), type: e.getAttribute('type'), name: e.getAttribute('name'),
        id: e.id || null, required: e.required === true, placeholder: e.getAttribute('placeholder'),
        label: Array.from(e.labels || []).map(l => l.textContent.trim()).join(' ') || e.getAttribute('aria-label'),
    });
    const fieldSelector = 'input:not([type=hidden]),select,textarea';
    const forms = Array.from(document.forms).map(f => ({
        name: f.getAttribute('name'), id: f.id || null, method: (f.getAttribute('method') || 'get').toLowerCase(),
        action: clean(f.getAttribute('action')), fields: Array.from(f.querySelectorAll(fieldSelector)).map(field),
    }));
    const loose = Array.from(document.querySelectorAll(fieldSelector)).filter(e => !e.form);
    if (loose.length) forms.push({ name: null, id: null, method: null, action: null, fields: loose.map(field) });
    const failed = performance.getEntriesByType('navigation').concat(performance.getEntriesByType('resource'))
        .filter(r => r.responseStatus >= 400)
        .map(r => 'HTTP ' + r.responseStatus + ' ' + clean(r.name));
    return { forms, errors: (window.__explorationErrors || []).concat(failed) };
}"""


async def collect_page_evidence(page: Any) -> dict[str, Any]:
    """Returns the page's forms (structure only, never values), JS errors and failed requests."""
    return json.loads(await page.evaluate(_EVIDENCE_JS))


async def focused_field_holds(page: Any, text: str) -> bool:
    """Whether the focused field now contains the text typed into it."""
    result = await page.evaluate(
        '(text) => { const e = document.activeElement; return !!e && (e.value === text || e.textContent === text); }',
        text,
    )
    return str(result).lower() == 'true'
