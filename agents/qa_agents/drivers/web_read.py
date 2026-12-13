"""
Reading a web page's controls in the page itself, by the same rules browser-use's reader uses (its ClickableElementDetector
and its serializer's containment filter), so a site learned through either web driver keys its controls alike
(docs/PLAYWRIGHT-MIGRATION.md, phase 2). Works in every engine: only page scripts, no Chrome DevTools calls.

The rules, as browser-use has them:
- what counts: a click listener; an iframe over 100 x 100; a label or span holding a field; a search-looking class, id or
  data value; focusable, editable, checkable, expandable or required things; the interactive tags; on*-handlers, tabindex,
  draggable; the interactive roles, written or implied (a table's rows and cells); a small icon with a class or a label;
  a pointer, grab or move cursor. A disabled or hidden element does not count.
- what is dropped: anything 99% inside a link, a button or a button-like element, unless it is a field, a label, itself
  button-like, or has an onclick, an aria-label or a clickable role.
- what is hidden: anything wholly under something opaque drawn over it, like the page under a modal (its paint order filter).
- where: the whole page, inside open shadow roots and same-origin iframes.
"""

from __future__ import annotations

from typing import Any

from qa_agents.knowledge.memory_graph import component_name
from qa_agents.learning_agent.task_groups import scope_fields
from qa_agents.learning_agent.understanding.widgets import SURVEY_JS as WIDGETS_JS

TOO_LITTLE_TEXT = 50  # characters, below which the page's meaning must be in pictures

# Run before any page script, in every frame: which elements had a click-like listener added. browser-use asks Chrome for
# the listeners; a page script can't, so it notes them as they are added
LISTENERS_JS = r"""(() => {
    if (window.__ntqClicky) return;
    const clicky = window.__ntqClicky = new WeakSet();
    const kinds = new Set(['click', 'mousedown', 'mouseup', 'pointerdown', 'pointerup', 'touchstart', 'touchend']);
    const add = EventTarget.prototype.addEventListener;
    EventTarget.prototype.addEventListener = function (type, ...rest) {
        if (kinds.has(type) && this instanceof Element) clicky.add(this);
        return add.call(this, type, ...rest);
    };
})();"""

CONTROLS_JS = r"""() => {
    const ROLES = new Set(['button', 'link', 'menuitem', 'option', 'radio', 'checkbox', 'tab', 'textbox', 'combobox', 'slider',
        'spinbutton', 'listbox', 'search', 'searchbox', 'row', 'cell', 'gridcell']);
    const TAGS = new Set(['button', 'input', 'select', 'textarea', 'a', 'details', 'summary', 'option', 'optgroup']);
    const SEARCH = ['search', 'magnify', 'glass', 'lookup', 'find', 'query', 'search-icon', 'search-btn', 'search-button', 'searchbox'];
    const NAME_FROM_CONTENT = new Set(['button', 'link', 'cell', 'gridcell', 'row', 'checkbox', 'radio', 'tab', 'menuitem', 'option',
        'switch', 'columnheader', 'rowheader', 'treeitem', 'heading']);
    const ids = window.__ntqIds || (window.__ntqIds = new WeakMap());
    let next = window.__ntqNext || 1;
    const idOf = e => { if (!ids.has(e)) ids.set(e, next++); return ids.get(e); };
    const clicky = e => !!(e.ownerDocument.defaultView.__ntqClicky && e.ownerDocument.defaultView.__ntqClicky.has(e))
        || typeof e.onclick === 'function' || typeof e.onmousedown === 'function';
    const tagOf = e => e.tagName.toLowerCase();
    const implied = e => {
        const tag = tagOf(e), type = (e.getAttribute('type') || 'text').toLowerCase();
        if (tag === 'a' && e.hasAttribute('href')) return 'link';
        if (tag === 'button' || (tag === 'input' && ['button', 'submit', 'reset', 'image'].includes(type))) return 'button';
        if (tag === 'input') return {checkbox: 'checkbox', radio: 'radio', range: 'slider', number: 'spinbutton', search: 'searchbox'}[type] || 'textbox';
        if (tag === 'textarea') return 'textbox';
        if (tag === 'select') return e.multiple || e.size > 1 ? 'listbox' : 'combobox';
        if (tag === 'option') return 'option';
        if (tag === 'tr' && e.closest('table')) return 'row';
        if ((tag === 'td') && e.closest('table')) return 'cell';
        if (tag === 'th') return 'columnheader';
        if (/^h[1-6]$/.test(tag)) return 'heading';
        if (tag === 'summary') return 'button';
        return '';
    };
    const roleOf = e => (e.getAttribute('role') || '').trim().split(/\s+/)[0] || implied(e);
    const style = e => e.ownerDocument.defaultView.getComputedStyle(e);
    const holdsField = (e, depth) => {
        if (depth <= 0) return false;
        for (const child of [...e.children, ...(e.shadowRoot ? e.shadowRoot.children : [])]) {
            if (['input', 'select', 'textarea'].includes(tagOf(child)) || holdsField(child, depth - 1)) return true;
        }
        return false;
    };
    const textOf = (node, skip) => {  // the text a person sees, skipping one control (a field's own label holds the field)
        if (node === skip) return '';
        if (node.nodeType === 3) return node.nodeValue;
        if (node.nodeType !== 1) return '';
        const tag = tagOf(node);
        if (['script', 'style', 'noscript', 'template'].includes(tag)) return '';
        if (tag === 'img') return node.getAttribute('alt') || '';
        if (tag === 'select') return node.selectedOptions && node.selectedOptions[0] ? node.selectedOptions[0].text : '';
        if (tag === 'input' || tag === 'textarea') return node.value || '';
        const s = style(node);
        if (s.display === 'none' || s.visibility === 'hidden') return '';
        const block = !s.display.startsWith('inline');
        const inner = [...node.childNodes, ...(node.shadowRoot ? node.shadowRoot.childNodes : [])].map(c => textOf(c, skip)).join('');
        return block ? ' ' + inner + ' ' : inner;
    };
    const clean = t => (t || '').replace(/\s+/g, ' ').trim();
    const allText = node => {  // every text node inside, as browser-use's get_all_children_text gives it: a select's every option
        if (node.nodeType === 3) return node.nodeValue;
        if (node.nodeType !== 1 && node.nodeType !== 11) return '';
        if (node.nodeType === 1 && ['script', 'style', 'noscript', 'template'].includes(tagOf(node))) return '';
        return [...node.childNodes, ...(node.shadowRoot ? node.shadowRoot.childNodes : [])].map(allText).join(' ');
    };
    const nameOf = (e, role) => {
        const doc = e.ownerDocument, tag = tagOf(e);
        const by = e.getAttribute('aria-labelledby');
        if (by) { const t = clean(by.split(/\s+/).map(i => { const l = doc.getElementById(i); return l ? textOf(l, e) : ''; }).join(' ')); if (t) return t; }
        const aria = clean(e.getAttribute('aria-label'));
        if (aria) return aria;
        if (['input', 'select', 'textarea'].includes(tag)) {
            const type = (e.getAttribute('type') || '').toLowerCase();
            if (tag === 'input' && ['submit', 'reset', 'button'].includes(type)) return clean(e.value) || (type === 'submit' ? 'Submit' : type === 'reset' ? 'Reset' : '');
            if (tag === 'input' && type === 'image') return clean(e.getAttribute('alt')) || 'Submit';
            const labels = e.labels ? [...e.labels] : [];
            const t = clean(labels.map(l => textOf(l, e)).join(' '));
            if (t) return t;
            return clean(e.getAttribute('title')) || clean(e.getAttribute('placeholder'));
        }
        if (tag === 'img') return clean(e.getAttribute('alt')) || clean(e.getAttribute('title'));
        if (NAME_FROM_CONTENT.has(role)) { const t = clean(textOf(e)); if (t) return t; }
        return clean(e.getAttribute('title'));
    };
    const bounds = (e, dx, dy) => { const r = e.getBoundingClientRect(); return {x: r.x + dx, y: r.y + dy, w: r.width, h: r.height}; };
    const shown = e => {
        const r = e.getBoundingClientRect(), s = style(e);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0
            && !e.closest('[aria-hidden=true]');
    };
    const counts = e => {
        const tag = tagOf(e), a = n => e.getAttribute(n);
        if (tag === 'html' || tag === 'body' || e.id === '__ntests_agent_cursor') return false;
        if (clicky(e)) return true;
        if ((tag === 'iframe' || tag === 'frame') && e.getBoundingClientRect().width > 100 && e.getBoundingClientRect().height > 100) return true;
        if (tag === 'label') { if (a('for')) return false; if (holdsField(e, 2)) return true; }
        if (tag === 'span' && holdsField(e, 2)) return true;
        const cls = (a('class') || '').toLowerCase(), id = (a('id') || '').toLowerCase();
        if (SEARCH.some(s => cls.includes(s) || id.includes(s))) return true;
        for (const at of e.attributes) if (at.name.startsWith('data-') && SEARCH.some(s => at.value.toLowerCase().includes(s))) return true;
        if (e.disabled || a('aria-disabled') === 'true' || a('aria-hidden') === 'true' || e.hidden) return false;
        if (e.isContentEditable && (a('contenteditable') !== null)) return true;
        if (e.tabIndex >= 0 && (TAGS.has(tag) || a('tabindex') !== null)) return true;
        if (['aria-checked', 'aria-expanded', 'aria-pressed', 'aria-selected', 'aria-keyshortcuts'].some(n => a(n) !== null)) return true;
        if (e.required || a('aria-required') === 'true' || ['inline', 'list', 'both'].includes(a('aria-autocomplete'))) return true;
        if (TAGS.has(tag)) return true;
        if (['onclick', 'onmousedown', 'onmouseup', 'onkeydown', 'onkeyup', 'tabindex'].some(n => a(n) !== null)) return true;
        if (a('draggable') === 'true') return true;
        if (ROLES.has(roleOf(e))) return true;
        const r = e.getBoundingClientRect();
        if (r.width >= 10 && r.width <= 50 && r.height >= 10 && r.height <= 50 && ['class', 'role', 'onclick', 'data-action', 'aria-label'].some(n => a(n) !== null)) return true;
        return ['pointer', 'grab', 'move'].includes(style(e).cursor);
    };
    const propagates = e => {
        const tag = tagOf(e), role = e.getAttribute('role');
        return tag === 'a' || tag === 'button' || (['div', 'span'].includes(tag) && ['button', 'combobox'].includes(role)) || (tag === 'input' && role === 'combobox');
    };
    const keptInside = e => {
        const tag = tagOf(e);
        return ['input', 'select', 'textarea', 'label'].includes(tag) || propagates(e) || e.hasAttribute('onclick')
            || clean(e.getAttribute('aria-label')) || ['button', 'link', 'checkbox', 'radio', 'tab', 'menuitem', 'option'].includes(e.getAttribute('role'));
    };
    const inside = (b, p) => {
        const x = Math.max(0, Math.min(b.x + b.w, p.x + p.w) - Math.max(b.x, p.x)), y = Math.max(0, Math.min(b.y + b.h, p.y + p.h) - Math.max(b.y, p.y));
        return b.w * b.h > 0 && (x * y) / (b.w * b.h) >= 0.99;
    };
    const rowOf = e => {
        for (let p = e.parentElement, n = 0; p && n < 12; p = p.parentElement, n++) {
            const role = (p.getAttribute('role') || '').toLowerCase();
            if (['tr', 'li', 'article'].includes(tagOf(p)) || ['row', 'listitem', 'article'].includes(role)) return clean(textOf(p)).slice(0, 200);
        }
        return '';
    };
    // browser-use's paint order filter (dom/serializer/paint_order.py): something drawn wholly over a control, opaque (a background
    // colour, opacity 0.8 or more), hides it, as a modal's backdrop hides the page under it. A page script has no paint order, so
    // the browser's own hit test says what lies on top, at five points of the control; one off screen is kept, as it can't be told
    const opaque = c => { const s = style(c); return s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent' && parseFloat(s.opacity || '1') >= 0.8; };
    const hiddenBehind = e => {
        const doc = e.ownerDocument, view = doc.defaultView, r = e.getBoundingClientRect();
        const points = [[0.5, 0.5], [0.15, 0.15], [0.85, 0.15], [0.15, 0.85], [0.85, 0.85]].map(([fx, fy]) => [r.x + fx * r.width, r.y + fy * r.height])
            .filter(([x, y]) => x >= 0 && y >= 0 && x < view.innerWidth && y < view.innerHeight);
        if (!points.length) return false;
        return points.every(([x, y]) => {
            for (const c of doc.elementsFromPoint(x, y)) {
                if (c === e || e.contains(c) || c.contains(e) || (c.id || '').startsWith('__ntests')) return false;
                if (opaque(c)) return true;
            }
            return false;
        });
    };
    const SKIP_ATTR = new Set(['style']);
    const list = [], out = [];
    const walk = (root, dx, dy, container, ancestors, tags, xpath) => {
        const seenTags = {};
        for (const e of root.children) {
            const tag = tagOf(e);
            seenTags[tag] = (seenTags[tag] || 0) + 1;
            const myPath = [...tags, tag], myXpath = xpath + '/' + tag + '[' + seenTags[tag] + ']';
            let box = container;
            if (shown(e) || e.shadowRoot || tag === 'iframe') {
                if (shown(e) && counts(e) && !hiddenBehind(e)) {
                    const b = bounds(e, dx, dy);
                    if (!(container && !keptInside(e) && inside(b, container))) {
                        const role = roleOf(e), attrs = {};
                        for (const at of e.attributes) if (!SKIP_ATTR.has(at.name)) attrs[at.name] = at.value.slice(0, 300);
                        const text = clean(allText(e)).slice(0, 200), name = nameOf(e, role).slice(0, 200);
                        const form = e.form || e.closest('form');
                        const record = {index: String(list.length), tag_name: tag, role, ax_name: name, text_content: text || name, attributes: attrs,
                            value: 'value' in e && tag !== 'button' && tag !== 'li' ? String(e.value) : '', bounds: [b.x, b.y, b.w, b.h],
                            states: {checked: !!e.checked, enabled: !e.disabled, required: !!e.required, focused: e.ownerDocument.activeElement === e},
                            backend_id: idOf(e), ancestors: ancestors.slice(), path: myPath, xpath: myXpath, form_id: form ? idOf(form) : null, in_form: !!form, is_interactive: true};
                        if (tag === 'select') record.options = [...e.options].slice(0, 50).map(o => ({text: clean(o.text), selected: o.selected}));
                        const row = rowOf(e);
                        if (row) record.row_text = row;
                        list.push(e);
                        out.push(record);
                    }
                }
                if (propagates(e) && shown(e)) box = bounds(e, dx, dy);
            }
            const mine = [idOf(e), ...ancestors];
            if (e.shadowRoot) walk(e.shadowRoot, dx, dy, box, mine, myPath, myXpath + '/#shadow');
            if (tag === 'iframe' || tag === 'frame') {
                let doc = null;
                try { doc = e.contentDocument; } catch (_) { doc = null; }  // another site's frame can't be read from here
                if (doc && doc.body) { const r = e.getBoundingClientRect(); walk(doc.body, dx + r.x, dy + r.y, null, mine, [...myPath, 'body'], myXpath + '/body'); }
            }
            walk(e, dx, dy, box, mine, myPath, myXpath);
        }
    };
    if (document.body) walk(document.body, 0, 0, null, [idOf(document.body), idOf(document.documentElement)], ['html', 'body'], '/html[1]/body[1]');
    window.__ntqNext = next;
    window.__ntqControls = list;
    return JSON.stringify(out);
}"""

# The same reading kept apart, for finding a control again after the page re-rendered: the controls an agent was shown stay where
# they were (window.__ntqControls), so their numbers still mean what they meant
REFIND_JS = CONTROLS_JS.replace('window.__ntqControls = list', 'window.__ntqFresh = list')
assert REFIND_JS != CONTROLS_JS

# Attributes that say what an element is rather than how it looks this moment, and class words that only say its passing state:
# browser-use's STATIC_ATTRIBUTES and DYNAMIC_CLASS_PATTERNS (dom/views.py), by which it finds an element again
STATIC_ATTRIBUTES = frozenset({
    'class', 'id', 'name', 'type', 'placeholder', 'aria-label', 'title', 'role', 'data-testid', 'data-test', 'data-cy', 'data-selenium',
    'for', 'required', 'disabled', 'readonly', 'checked', 'selected', 'multiple', 'accept', 'href', 'target', 'rel', 'aria-describedby',
    'aria-labelledby', 'aria-controls', 'aria-owns', 'aria-live', 'aria-atomic', 'aria-busy', 'aria-disabled', 'aria-hidden',
    'aria-pressed', 'aria-autocomplete', 'aria-checked', 'aria-selected', 'list', 'tabindex', 'alt', 'src', 'lang', 'itemscope',
    'itemtype', 'itemprop', 'pseudo', 'aria-valuemin', 'aria-valuemax', 'aria-valuenow', 'aria-placeholder'})
DYNAMIC_CLASS_WORDS = ('focus', 'hover', 'active', 'selected', 'disabled', 'animation', 'transition', 'loading', 'open', 'closed',
                       'expanded', 'collapsed', 'visible', 'hidden', 'pressed', 'checked', 'highlighted', 'current', 'entering', 'leaving')
UNIQUE_ATTRIBUTES = ('id', 'name', 'aria-label', 'data-testid', 'data-test', 'data-cy')


def _fingerprint(control: dict[str, Any], stable: bool) -> str:
    """Where it sits (its tags from the root), what it is (its lasting attributes) and its name, as browser-use hashes an element."""
    attrs = {}
    for key, value in (control.get('attributes') or {}).items():
        if key not in STATIC_ATTRIBUTES:
            continue
        if key == 'class' and stable:
            value = ' '.join(sorted(w for w in str(value).split() if not any(d in w.lower() for d in DYNAMIC_CLASS_WORDS)))
            if not value:
                continue
        attrs[key] = value
    return f"{'/'.join(control.get('path') or [])}|{''.join(f'{k}={v}' for k, v in sorted(attrs.items()))}|{control.get('ax_name') or ''}"


def same_control(old: dict[str, Any], fresh: list[dict[str, Any]]) -> int | None:
    """Which of a page's controls, read again, is the one read before: browser-use's five levels, strictest first. Its whole
    fingerprint; the fingerprint without passing class words; its XPath; its name, when one control of its tag has it; a lone
    id, name or label. None when nothing matches, or when the looser levels match more than one."""
    if not old.get('path'):
        return None  # read before paths were noted: nothing to match by
    # A control in a row, like each row's Delete, is only ever its own row's: once that row is gone, the next row's is not it
    fresh = [c if (c.get('row_text') or '') == (old.get('row_text') or '') else {} for c in fresh]
    for stable in (False, True):
        mark = _fingerprint(old, stable)
        found = [i for i, c in enumerate(fresh) if _fingerprint(c, stable) == mark]
        if found:
            return found[0]
    found = [i for i, c in enumerate(fresh) if old.get('xpath') and c.get('xpath') == old['xpath'] and c.get('tag_name') == old.get('tag_name')]
    if found:
        return found[0]
    name = old.get('ax_name')
    found = [i for i, c in enumerate(fresh) if name and c.get('ax_name') == name and c.get('tag_name') == old.get('tag_name')]
    if len(found) == 1:
        return found[0]
    for key in UNIQUE_ATTRIBUTES:
        value = (old.get('attributes') or {}).get(key)
        found = [i for i, c in enumerate(fresh) if value and (c.get('attributes') or {}).get(key) == value]
        if len(found) == 1:
            return found[0]
    return None


# What else a page shows: its texts, canvases, hidden links, repeated items, structure, entities, widgets and any CAPTCHA
_SURVEY_JS = (
    """() => {
    const seen = new Set(), texts = [];
    const selector = 'h1,h2,h3,h4,h5,h6,p,li,label,legend,caption,figcaption,th,td,[role=alert],[role=status]';
    for (const element of document.querySelectorAll(selector)) {
        if (texts.length >= 80 || element.closest('a,button,script,style,nav')) continue;
        const text = (element.innerText || '').trim().replace(/\\s+/g, ' ');
        if (text.length < 3 || text.length > 200 || seen.has(text) || !element.getClientRects().length) continue;
        seen.add(text);
        texts.push({tag: element.tagName.toLowerCase(), text});
    }
    const dialog = [...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')].some(e => e.getClientRects().length);
    // Links hidden until hovered or opened, like a menu's items, kept when what holds them is on show and small. A hidden link
    // on its own, which a site may set as a trap for bots, has no such holder
    const hidden_links = [];
    for (const a of document.querySelectorAll('a[href]')) {
        if (hidden_links.length >= 40 || a.getClientRects().length) continue;
        let holder = a.parentElement;
        while (holder && !holder.getClientRects().length) holder = holder.parentElement;
        if (!holder || holder === document.body || holder === document.documentElement || holder.querySelectorAll('a[href]').length > 30) continue;
        hidden_links.push({href: a.getAttribute('href'), text: (a.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 80)});
    }
    // The page's repeated items, like product cards or result rows: the container with the most look-alike children on show,
    // outside navigation. Found by structure, so it works on any site
    const kind = c => c.tagName + '.' + String(c.className || '').split(' ')[0];
    // Children that each hold a checkbox or radio are a filter's options, not the items: such a list counts only when the page has
    // no other, or a long brand filter would be taken for the products it filters
    // A table row with a checkbox to select it also holds its own buttons or links, like edit and delete: an option does not
    const option = c => !!c.querySelector('input[type=checkbox],input[type=radio]') && !c.querySelector('button,a[href]');
    let best = null, options = null, looked = 0;
    for (const el of document.body ? document.body.querySelectorAll('*') : []) {
        if (++looked > 4000) break;
        // A table row's cells are one item's fields, and a header names the columns: neither is the list of items
        if (el.children.length < 3 || el.tagName === 'TR' || el.closest('thead') || el.closest('nav,header,footer,select,[role=navigation],[role=menu]')) continue;
        const counts = {}, picked = {};
        // Only children with text: a slider's handles and bars are many look-alike empty spans, not the page's items
        for (const c of el.children) if (c.getClientRects().length && (c.textContent || '').trim()) {
            counts[kind(c)] = (counts[kind(c)] || 0) + 1;
            picked[kind(c)] = (picked[kind(c)] || 0) + (option(c) ? 1 : 0);
        }
        for (const [k, n] of Object.entries(counts)) {
            if (n < 3) continue;
            if (picked[k] === n) { if (!options || n > options.n) options = {el, k, n}; }
            else if (!best || n > best.n) best = {el, k, n};
        }
    }
    best = best || options;
    const items = best ? [...best.el.children].filter(c => kind(c) === best.k && c.getClientRects().length)
        .map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 150)).filter(Boolean).slice(0, 200) : [];  // 200: a feed scrolled through is checked for rows shown twice
    // The page's structure as tag paths outside navigation, for telling pages built from one template apart from others
    const structure = [], skip = new Set(['NAV', 'HEADER', 'FOOTER', 'SCRIPT', 'STYLE', 'SVG', 'NOSCRIPT']);
    const walk = (el, path, depth) => {
        for (const c of el.children) {
            if (structure.length >= 800 || depth > 12 || skip.has(c.tagName)) continue;
            const p = path + '>' + c.tagName.toLowerCase();
            structure.push(p);
            walk(c, p, depth + 1);
        }
    };
    if (document.body) walk(document.body, 'body', 0);
    // What the page declares it is about, by web standards: schema.org types and the columns of its tables
    const types = new Set(), collect = node => {
        if (Array.isArray(node)) return node.forEach(collect);
        if (!node || typeof node !== 'object') return;
        [].concat(node['@type'] || []).forEach(t => types.add(String(t).split('/').pop()));
        if (node['@graph']) collect(node['@graph']);
    };
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) { try { collect(JSON.parse(s.textContent)); } catch (e) {} }
    for (const e of document.querySelectorAll('[itemtype]')) types.add(String(e.getAttribute('itemtype')).split('/').pop());
    const tables = [...document.querySelectorAll('table')].filter(t => t.getClientRects().length).slice(0, 3)
        .map(t => [...t.querySelectorAll('th')].map(th => (th.innerText || '').trim()).filter(Boolean).slice(0, 8));
"""
    + WIDGETS_JS
    + """
    // A CAPTCHA, by the widgets every provider ships and the words every one uses
    const captchaFrame = [...document.querySelectorAll('iframe')].find(f => /recaptcha|hcaptcha|turnstile|captcha|arkoselabs|funcaptcha/i.test(f.src || ''));
    const captchaBox = document.querySelector('.g-recaptcha,.h-captcha,.cf-turnstile,[data-sitekey],[id*=captcha i],[class*=captcha i],[name*=captcha i],img[alt*=captcha i]');
    const captchaWords = /\\b(i'?m not a robot|verify (that )?you are (a )?human|verify you are not a robot|are you a robot)\\b/i.exec(document.body ? document.body.innerText : '');
    const captcha = captchaFrame ? 'a CAPTCHA frame from ' + new URL(captchaFrame.src, location.href).hostname
        : captchaBox ? 'a CAPTCHA widget' : captchaWords ? 'the words "' + captchaWords[0] + '"' : '';
    return JSON.stringify({texts, canvases: document.querySelectorAll('canvas').length, dialog, hidden_links, items, structure, entities: {types: [...types].slice(0, 10), tables}, widgets, captcha});
}"""
)


def name_the_nameless(controls: list[dict[str, Any]]) -> None:
    """A control with no name still exists, so it gets one from its class and its place among others like it."""
    counts: dict[str, int] = {}
    for control in controls:
        if component_name(control):
            continue
        attrs = control.get('attributes') or {}
        kind = f"{control.get('tag_name')} {str(attrs.get('class') or '').split(' ')[0]}".strip()
        counts[kind] = counts.get(kind, 0) + 1
        control['label'] = f'unnamed {kind} {counts[kind]}'
        control['unnamed'] = True


def finish_controls(controls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What both web drivers do to the controls they read: a name for each nameless one, each field scoped to the button that
    sends it."""
    name_the_nameless(controls)
    scope_fields(controls)
    return controls
