"""
Web only: what the mobile-web and localization specialists read of a page, as plain facts they judge
(qa_agents/specialists/mobile.py and localization.py). Another platform's driver fills the same shape from its own layout.
"""

# Facts of the open page at the size, locale and time zone the browser has: its viewport meta, what sticks out sideways, the
# controls too small to tap, text too small to read, fixed bars over the content, text cut off, the direction rows run in, the
# visible text blocks, and the date and number shapes this locale writes.
LAYOUT_JS = r"""() => {
    // A phone browser widens its layout to fit a page too wide for it, so the screen's own width is the measure there
    const vw = Math.min(window.innerWidth, screen.width || window.innerWidth), vh = Math.min(window.innerHeight, screen.height || window.innerHeight);
    const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0; };
    const where = e => { const p = []; for (let n = e; n && n.nodeType === 1 && p.length < 4; n = n.parentElement) {
        p.unshift(n.tagName.toLowerCase() + (n.id ? '#' + n.id : n.classList.length ? '.' + n.classList[0] : '')); } return p.join('>'); };
    const words = e => (e.innerText || e.getAttribute('aria-label') || e.value || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    const meta = document.querySelector('meta[name=viewport]');
    // What sticks out past the right edge (or the left, in a right-to-left page)
    const wide = [];
    for (const e of document.body ? document.body.querySelectorAll('*') : []) {
        if (wide.length >= 5 || !shown(e) || e.id === '__ntests_agent_cursor') continue;
        const r = e.getBoundingClientRect();
        if ((r.right > vw + 1 || r.left < -1) && getComputedStyle(e).position !== 'fixed') {
            let inside = false; for (let n = e.parentElement; n; n = n.parentElement) { const o = getComputedStyle(n).overflowX; if (o === 'auto' || o === 'scroll' || o === 'hidden') { inside = n !== document.body && n !== document.documentElement; break; } }
            if (!inside && !wide.some(w => w.el.contains(e))) wide.push({el: e, where: where(e), width: Math.round(r.width), right: Math.round(r.right)});
        }
    }
    // Targets under 24 by 24 CSS pixels (WCAG 2.2 2.5.8), unless a link sits in a sentence or nothing else is within its 24px circle
    const pick = 'a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[onclick]';
    const targets = [...document.querySelectorAll(pick)].filter(shown).filter(e => !e.closest('[aria-hidden=true]'));
    const rects = targets.map(e => e.getBoundingClientRect());
    const small = [];
    targets.forEach((e, i) => {
        const r = rects[i];
        if (r.width >= 24 && r.height >= 24) return;
        if (e.tagName === 'A' && e.parentElement && /\S/.test((e.parentElement.innerText || '').replace(e.innerText || '', '')) && getComputedStyle(e).display === 'inline') return;
        const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
        const near = rects.some((o, j) => j !== i && !targets[j].contains(e) && !e.contains(targets[j])
            && Math.max(o.left - cx, 0, cx - o.right) ** 2 + Math.max(o.top - cy, 0, cy - o.bottom) ** 2 < 24 * 24);
        if (near) small.push({where: where(e), name: words(e), width: Math.round(r.width), height: Math.round(r.height)});
    });
    // Text smaller than 12px, by how much of it there is
    let tiny = 0, sample = '', totalText = 0;
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const t = n.textContent.trim(); if (!t || !n.parentElement || !shown(n.parentElement)) continue;
        const tag = n.parentElement.tagName; if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') continue;
        totalText += t.length;
        if (parseFloat(getComputedStyle(n.parentElement).fontSize) < 12) { tiny += t.length; if (!sample) sample = where(n.parentElement) + ': ' + t.slice(0, 40); }
    }
    // Fixed and sticky bars, and how much of the screen they hold
    const fixed = [...document.querySelectorAll('body *')].filter(e => shown(e) && ['fixed', 'sticky'].includes(getComputedStyle(e).position)
        && e.id !== '__ntests_agent_cursor' && !e.closest('dialog,[role=dialog],[aria-modal=true]'))
        .map(e => { const r = e.getBoundingClientRect(); const h = Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
                    const w = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)); return {where: where(e), share: (w * h) / (vw * vh)}; })
        .filter(f => f.share > 0.02);
    // Text cut off: a box whose words don't fit and which hides the rest, or an ellipsis
    const cut = [];
    for (const e of document.querySelectorAll('body *')) {
        if (cut.length >= 8 || e.children.length > 2 || !shown(e) || cut.some(c => c.el.contains(e))) continue;
        const s = getComputedStyle(e); const t = (e.innerText || '').trim();
        if (!t || t.length < 2) continue;
        const hides = s.overflow === 'hidden' || s.overflowX === 'hidden' || s.textOverflow === 'ellipsis' || s.whiteSpace === 'nowrap';
        if (hides && (e.scrollWidth > e.clientWidth + 2 || e.scrollHeight > e.clientHeight + 4 && s.overflowY === 'hidden'))
            cut.push({el: e, where: where(e), text: t.slice(0, 60), needs: e.scrollWidth, has: e.clientWidth});
    }
    // Rows of things side by side: in which direction their items run, first to last
    const rows = [];
    for (const e of document.querySelectorAll('nav,header,footer,[role=navigation],ul,ol,menu,.row,[class*=bar],[class*=menu]')) {
        if (rows.length >= 8 || !shown(e)) continue;
        const kids = [...e.children].filter(shown); if (kids.length < 3) continue;
        const xs = kids.map(k => k.getBoundingClientRect()); if (new Set(xs.map(r => Math.round(r.top))).size !== 1) continue;
        const rightward = xs.every((r, i) => i === 0 || r.left > xs[i - 1].left), leftward = xs.every((r, i) => i === 0 || r.left < xs[i - 1].left);
        rows.push({where: where(e), runs: rightward ? 'ltr' : leftward ? 'rtl' : 'mixed', direction: getComputedStyle(e).direction});
    }
    const aligned = [...document.querySelectorAll('p,li,h1,h2,h3,td')].filter(shown).slice(0, 60)
        .map(e => ({where: where(e), align: getComputedStyle(e).textAlign, direction: getComputedStyle(e).direction}));
    const blocks = [...document.querySelectorAll('h1,h2,h3,h4,p,li,button,a,label,th,td,option,[role=button]')].filter(shown).slice(0, 200)
        .map(e => ({where: where(e), text: (e.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 200)})).filter(b => b.text);
    const lang = navigator.language;
    const sampleDate = new Intl.DateTimeFormat(lang, {year: 'numeric', month: '2-digit', day: '2-digit'}).formatToParts(new Date(2033, 10, 22));
    const num = new Intl.NumberFormat(lang).formatToParts(1234567.5);
    return JSON.stringify({
        viewport: {width: vw, height: vh, meta: meta ? meta.content : null, scroll_width: document.documentElement.scrollWidth},
        too_wide: wide.map(w => ({where: w.where, width: w.width, right: w.right})), small_targets: small.slice(0, 10), targets: targets.length,
        tiny_text: {chars: tiny, of: totalText, sample}, fixed, cut: cut.map(({el, ...c}) => c), rows, aligned, blocks,
        lang: document.documentElement.lang || '', dir: document.documentElement.dir || getComputedStyle(document.documentElement).direction,
        locale: {language: lang, zone: Intl.DateTimeFormat().resolvedOptions().timeZone, offset: -new Date().getTimezoneOffset(),
                 date: sampleDate.map(p => [p.type, p.value]), group: (num.find(p => p.type === 'group') || {}).value || '',
                 decimal: (num.find(p => p.type === 'decimal') || {}).value || '.'},
        text: document.body ? document.body.innerText.slice(0, 20000) : ''});
}"""
