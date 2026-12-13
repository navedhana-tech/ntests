"""
The agent's own pointer: where it is between actions, the path it takes to a control, and how fast it goes. Only the page's
input system is used (Chrome DevTools Input events), never the computer's mouse or keyboard, so a person can keep using theirs
while a run is on screen. When a run is watched, the pointer is drawn in the page as a coloured arrow named "agent", so it is
never taken for the person's own.

Pace: 'fast' for benches (a short path, no waits), 'human' for watched runs (a curved, eased path, short pauses, typing at a
person's speed).
"""

from __future__ import annotations

import json
import math
import random

PACES = ('fast', 'human')
LONG_TEXT = 200  # characters: longer text is pasted, as a person pastes a long passage rather than typing it

# Each agent's own colour, so a person watching knows which agent is acting: its pointer, its name tag, the box around the control
# it is about to use, and its lines in the transcript. Any other agent gets the first
AGENT_COLORS = {
    'agent': '#7c3aed', 'learning': '#7c3aed', 'functional': '#2563eb', 'accessibility': '#16a34a', 'compatibility': '#d97706',
    'mobile': '#db2777', 'localization': '#0891b2', 'performance': '#dc2626', 'security': '#334155', 'visual': '#a16207',
}


def color_of(agent: str) -> str:
    return AGENT_COLORS.get(agent, AGENT_COLORS['agent'])


# Drawn in the top page: never in the way of events (pointer-events: none), hidden from screen readers, and from every screenshot
# (HIDE_OVERLAY_JS), so the LLM and the visual checks see the site, never the agent's own drawing
CURSOR_JS = r"""(x, y, pressed, name, color) => {
    name = name || 'agent'; color = color || '#7c3aed';
    let c = document.getElementById('__ntests_agent_cursor');
    if (c && c.dataset.agent !== name) { c.remove(); c = null; }
    if (!c) {
        c = document.createElement('div');
        c.id = '__ntests_agent_cursor';
        c.dataset.agent = name;
        c.setAttribute('aria-hidden', 'true');
        // A popover sits in the browser's top layer, so a modal dialog, which is there too, does not hide it
        c.setAttribute('popover', 'manual');
        c.style.cssText = 'position:fixed;inset:auto;left:0;top:0;margin:0;padding:0;border:0;background:transparent;overflow:visible;'
            + 'z-index:2147483647;pointer-events:none;transition:none;will-change:transform';
        c.innerHTML = '<svg width="22" height="26" viewBox="0 0 22 26" style="display:block;filter:drop-shadow(0 1px 2px rgba(0,0,0,.45))">'
            + '<path d="M2 2 L2 21 L7.5 16 L11 24 L14.5 22.5 L11 15 L18.5 15 Z" fill="' + color + '" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>'
            + '<span style="position:absolute;left:16px;top:20px;background:' + color + ';color:#fff;font:600 10px/1 system-ui,sans-serif;'
            + 'padding:3px 5px;border-radius:6px;white-space:nowrap;box-shadow:0 1px 2px rgba(0,0,0,.3)"></span>';
        c.querySelector('span').textContent = name;
        (document.body || document.documentElement).appendChild(c);
    }
    // Shown again above anything opened after it in the top layer, like a dialog opened a moment ago
    try {
        const shown = c.matches(':popover-open');
        if (!shown) c.showPopover();
        else if (document.querySelector('dialog[open]')) { c.hidePopover(); c.showPopover(); }
    } catch (e) {}
    c.style.transform = `translate(${x - 2}px, ${y - 2}px)`;
    if (pressed) {
        const r = document.createElement('div');
        r.setAttribute('aria-hidden', 'true');
        r.style.cssText = 'position:absolute;left:-12px;top:-12px;width:28px;height:28px;border-radius:50%;border:2px solid ' + color + ';'
            + 'pointer-events:none;opacity:.9;transform:scale(.3);transition:transform .35s ease-out,opacity .35s ease-out';
        c.appendChild(r);
        requestAnimationFrame(() => { r.style.transform = 'scale(1.4)'; r.style.opacity = '0'; });
        setTimeout(() => r.remove(), 400);
    }
    return 'ok';
}"""

# A box in the agent's colour around the control it is about to use, named, gone after a moment
HIGHLIGHT_JS = r"""([x, y, w, h, label, color]) => {
    let b = document.getElementById('__ntests_agent_highlight');
    if (!b) {
        b = document.createElement('div');
        b.id = '__ntests_agent_highlight';
        b.setAttribute('aria-hidden', 'true');
        b.setAttribute('popover', 'manual');
        b.innerHTML = '<span></span>';
        document.documentElement.appendChild(b);
    }
    b.style.cssText = `position:fixed;inset:auto;left:${x - 3}px;top:${y - 3}px;width:${w + 6}px;height:${h + 6}px;margin:0;padding:0;`
        + `border:2px solid ${color};border-radius:5px;background:${color}1a;overflow:visible;z-index:2147483646;pointer-events:none;`
        + 'box-sizing:border-box;transition:opacity .4s;opacity:1';
    const tag = b.firstChild;
    tag.textContent = label;
    tag.style.cssText = `position:absolute;left:-2px;top:-18px;background:${color};color:#fff;font:600 10px/1 system-ui,sans-serif;`
        + 'padding:3px 5px;border-radius:4px 4px 4px 0;white-space:nowrap;max-width:300px;overflow:hidden;text-overflow:ellipsis';
    try { if (!b.matches(':popover-open')) b.showPopover(); } catch (e) {}
    clearTimeout(b.__fade);
    b.__fade = setTimeout(() => { b.style.opacity = '0'; }, 1200);
    return 'ok';
}"""

# The agent's own words at the foot of the page, the newest last: what it is doing and why, in its colour. Outside the body, so
# the page's text, as the agent reads it, never holds it
TRANSCRIPT_JS = r"""(lines, hidden) => {
    let panel = document.getElementById('learning-agent-status');
    if (!panel) {
        panel = document.createElement('div');
        panel.id = 'learning-agent-status';
        panel.setAttribute('aria-hidden', 'true');
        panel.setAttribute('popover', 'manual');
        panel.style.cssText = 'all:initial;position:fixed;inset:auto;left:50%;bottom:10px;transform:translateX(-50%);margin:0;z-index:2147483647;'
            + 'pointer-events:none;background:rgba(20,20,20,.88);color:#fff;font:12px/1.45 system-ui,sans-serif;padding:6px 10px;border:0;'
            + 'border-radius:8px;max-width:min(720px,90vw);box-shadow:0 2px 8px rgba(0,0,0,.35)';
        document.documentElement.appendChild(panel);
    }
    panel.replaceChildren(...lines.map(([agent, color, text], i) => {
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;gap:6px;align-items:baseline;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;'
            + (i === lines.length - 1 ? 'font-weight:600' : 'opacity:' + (0.45 + 0.55 * (i + 1) / lines.length));
        const tag = document.createElement('span');
        tag.textContent = agent;
        tag.style.cssText = 'flex:none;background:' + color + ';color:#fff;font-size:10px;font-weight:600;padding:1px 5px;border-radius:4px';
        const words = document.createElement('span');
        words.textContent = text;
        words.style.cssText = 'overflow:hidden;text-overflow:ellipsis';
        row.append(tag, words);
        return row;
    }));
    panel.dataset.latest = lines.length ? lines[lines.length - 1][2] : '';
    panel.style.display = lines.length && !hidden ? 'block' : 'none';
    try { if (lines.length && !panel.matches(':popover-open')) panel.showPopover(); } catch (e) {}
    return 'ok';
}"""

OVERLAY_IDS = ('__ntests_agent_cursor', '__ntests_agent_highlight', 'learning-agent-status')
HIDE_OVERLAY_JS = """(hidden) => { for (const id of IDS) { const e = document.getElementById(id); if (e) e.style.visibility = hidden ? 'hidden' : 'visible'; } return 'ok'; }""".replace(
    'IDS', json.dumps(list(OVERLAY_IDS)))


class Cursor:
    def __init__(self, pace: str = 'fast', seed: int | None = None):
        if pace not in PACES:
            raise ValueError(f'pace is one of {", ".join(PACES)}')
        self.pace = pace
        self.x: float | None = None
        self.y: float | None = None
        self.rng = random.Random(seed)
        self.moves: list[tuple[float, float]] = []  # every point the pointer was sent to, for checks

    @property
    def human(self) -> bool:
        return self.pace == 'human'

    def path(self, x: float, y: float) -> list[tuple[float, float]]:
        """The points from where the pointer is to (x, y): a gentle curve, slow at both ends, as a hand moves. Ends at (x, y)."""
        if self.x is None or self.y is None:
            self.x, self.y = max(x - 120, 0), max(y - 60, 0)  # the first move comes from somewhere, so the page sees an approach
        x0, y0 = self.x, self.y
        distance = math.hypot(x - x0, y - y0)
        steps = max(8, min(40, int(distance / 25))) if self.human else 3
        bend = self.rng.uniform(-0.15, 0.15) * distance
        # one control point, pushed sideways from the middle of the straight line
        nx, ny = (-(y - y0) / distance, (x - x0) / distance) if distance else (0.0, 0.0)
        cx, cy = (x0 + x) / 2 + nx * bend, (y0 + y) / 2 + ny * bend
        points = []
        for i in range(1, steps + 1):
            t = i / steps
            t = t * t * (3 - 2 * t)  # ease in and out
            points.append(((1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x, (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y))
        points[-1] = (x, y)
        if not self.human and distance > 4:
            # A hand slows as it lands: a few small moves on the target, which menus built to ignore a passing pointer wait for
            points[-1:] = [(x - 3, y - 1), (x - 1, y), (x, y)]
        return points

    def arrived(self, x: float, y: float) -> None:
        self.x, self.y = x, y
        self.moves.append((x, y))

    def step_pause(self) -> float:
        return self.rng.uniform(0.006, 0.014) if self.human else 0.0

    def settle_pause(self) -> float:
        """Before pressing, as the eye checks the pointer is on the thing."""
        return self.rng.uniform(0.08, 0.16) if self.human else 0.0

    def key_pause(self) -> float:
        return self.rng.uniform(0.035, 0.11) if self.human else 0.0

    def aim(self) -> tuple[float, float]:
        """Where in a control's box to press, as shares of its width and height: somewhere in its middle, not always the centre."""
        return self.rng.uniform(0.3, 0.7), self.rng.uniform(0.3, 0.7)


def point_in_quad(quad: list[float], fx: float, fy: float) -> tuple[float, float]:
    """The point at shares (fx, fy) of a box given as Chrome's quad: corners top-left, top-right, bottom-right, bottom-left."""
    x0, y0, x1, y1, _, _, x3, y3 = quad
    return x0 + fx * (x1 - x0) + fy * (x3 - x0), y0 + fx * (y1 - y0) + fy * (y3 - y0)
