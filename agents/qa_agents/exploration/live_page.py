"""
Read-only access to the live page over CDP, for the two things exploration needs from it
beyond Browser Use's own state summary: checking locators and collecting test evidence.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

def _outside_iframes(node: Any) -> bool:
    """A page-level Playwright locator can't reach into an iframe without a frame locator."""
    parent = getattr(node, 'parent_node', None)
    while parent is not None:
        if str(getattr(parent, 'tag_name', '') or '').lower() == 'iframe':
            return False
        parent = getattr(parent, 'parent_node', None)
    return True


def _ax_field(node: Any, field: str) -> str:
    return str(getattr(getattr(node, 'ax_node', None), field, '') or '')


class _NodeLocator:
    """The Locator interface RuntimeLocatorValidator uses, over nodes Browser Use already observed."""

    def __init__(self, nodes: list[Any]):
        self._nodes = nodes

    @property
    def first(self) -> _NodeLocator:
        return self

    async def count(self) -> int:
        return len(self._nodes)

    async def evaluate(self, _function_source: str) -> dict[str, Any]:
        node = self._nodes[0]
        return {
            'tag_name': str(node.tag_name or '').lower(),
            'role': _ax_field(node, 'role') or None,
            'ax_name': _ax_field(node, 'name'),
            'attributes': dict(node.attributes or {}),
        }


class _CssLocator:
    def __init__(self, page: Any, selector: str):
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _CssLocator:
        return self

    async def count(self) -> int:
        return len(await self._page.get_elements_by_css_selector(self._selector))

    async def evaluate(self, function_source: str) -> dict[str, Any]:
        elements = await self._page.get_elements_by_css_selector(self._selector)
        result = await elements[0].evaluate(f'() => ({function_source})(this)')
        return json.loads(result) if result else {}


class LivePageLocators:
    """
    Lets RuntimeLocatorValidator, which expects a Playwright page, run on a Browser Use page.
    Role, label, placeholder and xpath lookups read the selector map, so they cost no browser calls.
    """

    def __init__(self, page: Any, current_url: str, selector_map: dict[int, Any]):
        self._page = page
        self._url = current_url
        self._nodes = [n for n in selector_map.values() if _outside_iframes(n)]

    def url(self) -> str:
        return self._url

    def get_by_test_id(self, value: str) -> _CssLocator:
        return _CssLocator(self._page, f'[data-testid="{value}"]')

    def get_by_label(self, value: str) -> _NodeLocator:
        wanted = value.lower()
        fields = ('input', 'select', 'textarea', 'button')
        return _NodeLocator([
            n for n in self._nodes
            if str(n.tag_name or '').lower() in fields and wanted in _ax_field(n, 'name').lower()
        ])

    def get_by_placeholder(self, value: str) -> _NodeLocator:
        wanted = value.lower()
        return _NodeLocator([n for n in self._nodes if wanted in str((n.attributes or {}).get('placeholder') or '').lower()])

    def get_by_role(self, role: str, name: str | None = None) -> _NodeLocator:
        role = role.removeprefix('role=')
        wanted = (name or '').lower()
        return _NodeLocator([
            n for n in self._nodes
            if _ax_field(n, 'role') == role and wanted in _ax_field(n, 'name').lower()
        ])

    def locator(self, selector: str) -> _NodeLocator | _CssLocator:
        if selector.startswith('xpath='):
            xpath = selector.removeprefix('xpath=').lstrip('/')
            return _NodeLocator([n for n in self._nodes if str(n.xpath or '').lstrip('/') == xpath])
        return _CssLocator(self._page, selector)


# Collects errors from the moment each document starts, since they cannot be read afterwards.
ERROR_CAPTURE_SCRIPT = r"""(() => {
    if (window.__explorationErrors) return;
    const errors = window.__explorationErrors = [];
    const add = text => { if (errors.length < 50) errors.push(String(text).slice(0, 500)); };
    const consoleError = console.error;
    console.error = (...args) => { add('console.error: ' + args.join(' ')); consoleError.apply(console, args); };
    window.addEventListener('error', e => add('Uncaught error: ' + e.message));
    window.addEventListener('unhandledrejection', e => add('Unhandled rejection: ' + e.reason));

    // API calls. Of what is sent, only field names: the values can be secrets.
    // Kept in the tab's session storage too, so a form whose answer loads a new page still shows what the server said
    let kept = [];
    try { kept = JSON.parse(sessionStorage.getItem('__explorationCalls') || '[]'); } catch (e) {}
    const calls = window.__explorationCalls = kept;
    const fieldNames = body => {
        try {
            if (body instanceof URLSearchParams || body instanceof FormData) return Array.from(body.keys());
            if (typeof body === 'string') return Object.keys(JSON.parse(body));
        } catch (e) {}
        return [];
    };
    const record = (method, url, fields, status, started, response) => {
        if (calls.length >= 100) calls.splice(0, calls.length - 99);
        calls.push({
            method: (method || 'GET').toUpperCase(), url: String(url), fields, status,
            ms: Math.round(performance.now() - started), response: String(response || '').slice(0, 2000), at: Date.now(),
        });
        try { sessionStorage.setItem('__explorationCalls', JSON.stringify(calls.map(c => ({...c, response: c.response.slice(0, 200)})))); } catch (e) {}
    };
    const realFetch = window.fetch;
    window.fetch = async (input, init = {}) => {
        const started = performance.now();
        const url = input && input.url ? input.url : input;
        const method = init.method || (input && input.method);
        const fields = fieldNames(init.body);
        try {
            const response = await realFetch(input, init);
            response.clone().text().then(text => record(method, url, fields, response.status, started, text)).catch(() => {});
            return response;
        } catch (e) {
            record(method, url, fields, 0, started, String(e));
            throw e;
        }
    };
    const open = XMLHttpRequest.prototype.open, send = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
        this.__call = { method, url };
        return open.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function (body) {
        const started = performance.now(), info = this.__call || {};
        this.addEventListener('loadend', () => {
            let text = '';
            try { text = this.responseType === '' || this.responseType === 'text' ? this.responseText : ''; } catch (e) {}
            record(info.method, info.url, fieldNames(body), this.status, started, text);
        });
        return send.apply(this, arguments);
    };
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
    const load = performance.getEntriesByType('navigation')[0];
    return {
        forms, errors: (window.__explorationErrors || []).concat(failed),
        title: document.title,
        // A frame's text from the same site is on the page a person sees, like the thanks a form in a frame shows; another
        // site's frame can't be read from here
        text: [document.body ? document.body.innerText : '', ...[...document.querySelectorAll('iframe')].map(f => {
            try { return f.contentDocument && f.contentDocument.body ? f.contentDocument.body.innerText : ''; } catch (e) { return ''; }
        })].filter(Boolean).join('\n').slice(0, 20000),
        calls: window.__explorationCalls || [],
        load_ms: load ? Math.round(load.duration) : null,
    };
}"""


async def collect_page_evidence(page: Any) -> dict[str, Any]:
    """Returns the page's forms (structure only, never values), JS errors, failed requests, visible text, API calls and load time."""
    return json.loads(await page.evaluate(_EVIDENCE_JS))


async def focused_field_holds(page: Any, text: str) -> bool:
    """Whether the focused field now contains the text typed into it."""
    result = await page.evaluate(
        '(text) => { const e = document.activeElement; return !!e && (e.value === text || e.textContent === text); }',
        text,
    )
    return str(result).lower() == 'true'
