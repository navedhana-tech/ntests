"""
The visual reviewer: each screen's picture at each viewport against its approved baseline.

What changes on its own is masked in both pictures before they are compared: times and dates, frames such as ads, video,
live regions, what the site marks data-qa-mask, and the agent's own pointer, which is never in the picture. The comparison is
perceptual, not pixel for pixel: both are blurred a little, so anti-aliasing and sub-pixel shifts don't count, and only a
clear change in colour counts. A screen whose changed share is past the threshold (0.2% by default) is a fault, with the box
of what changed. Only the viewport is compared, as a person first sees it.

Baselines are kept per page template and viewport. The first picture of a screen becomes its baseline. A changed one is kept
as a candidate: a person approves it in the app, and it becomes the baseline, or rejects it, and the change stays a fault.
Changes since the last passing build are risks for the gate.

A picture the screen shows that did not load is a fault of its own, baseline or not: a broken image is broken on the
first visit too. So is a button or link whose label misspells a common word, like "Serch".
"""

from __future__ import annotations

import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qa_agents.knowledge.memory_graph import component_name
from qa_agents.specialists.base import Fault

KIND = 'visual'
VIEWPORTS = {'desktop': (1280, 800), 'mobile': (390, 844)}
CHECKED = ['looks-changed', 'broken-image', 'misspelled-label']
THRESHOLD = 0.002  # share of the picture that changed clearly
MIN_PIXELS = 60  # fewer changed pixels than this is noise, whatever the share
APPROVED, CANDIDATE = 'approved', 'candidate'
# ponytail: common words on buttons and links, not a dictionary; a misspelling of a word not here goes unseen
LABEL_WORDS = frozenset([
    'search', 'submit', 'cancel', 'continue', 'checkout', 'logout', 'register', 'password', 'email', 'address',
    'contact', 'account', 'basket', 'order', 'orders', 'product', 'products', 'category', 'categories', 'filter',
    'delete', 'update', 'remove', 'close', 'previous', 'settings', 'setting', 'profile', 'message', 'subscribe',
    'download', 'upload', 'confirm', 'details', 'detail', 'quantity', 'payment', 'shipping', 'billing', 'language',
    'welcome', 'compare', 'favourites', 'favorites', 'rentals', 'rental', 'support', 'invoice', 'invoices', 'customer',
    'customers', 'employee', 'employees', 'report', 'reports',
])


def _one_letter_off(word: str, known: str) -> bool:
    """A letter left out of known, like "serch", or two side by side swapped, like "saerch"."""
    if len(word) == len(known) - 1:
        return any(known[:i] + known[i + 1:] == word for i in range(len(known)))
    return len(word) == len(known) and sorted(word) == sorted(known) and sum(a != b for a, b in zip(word, known, strict=True)) == 2 \
        and any(word[i] == known[i + 1] and word[i + 1] == known[i] for i in range(len(word) - 1))


def misspelled(labels: list[str]) -> list[tuple[str, str]]:
    """(as written, meant) for each label word that is a common word with one letter left out or two swapped."""
    found = []
    for label in dict.fromkeys(labels):
        for word in re.findall(r'[A-Za-z]{5,}', label):
            low = word.lower()
            meant = next((k for k in sorted(LABEL_WORDS) if len(k) >= 6 and low not in LABEL_WORDS and k != low + 's' and _one_letter_off(low, k)), None)
            if meant:
                found.append((word, meant))
    return found


def masked(png: bytes, boxes: list[list[int]]) -> Any:
    from PIL import Image, ImageDraw

    image = Image.open(io.BytesIO(png)).convert('RGB')
    draw = ImageDraw.Draw(image)
    for left, top, right, bottom in boxes:
        draw.rectangle([left - 2, top - 2, right + 2, bottom + 2], fill=(255, 0, 255))
    return image


def difference(before: bytes, after: bytes, masks: list[list[int]]) -> tuple[float, list[int] | None]:
    """The share of the picture that changed clearly, and the box around the change, with `masks` painted out of both. A picture
    of another size is all changed."""
    from PIL import ImageChops, ImageFilter

    a, b = masked(before, masks), masked(after, masks)
    if a.size != b.size:
        return 1.0, [0, 0, *b.size]
    blur = ImageFilter.GaussianBlur(1)
    changed = ImageChops.difference(a.filter(blur), b.filter(blur)).convert('L').point(lambda v: 255 if v > 24 else 0)  # pyright: ignore[reportOperatorIssue]
    count = changed.histogram()[255]
    if count < MIN_PIXELS:
        return 0.0, None
    return round(count / (a.size[0] * a.size[1]), 4), list(changed.getbbox() or [])


class Baselines:
    """The approved picture of each screen at each viewport, and a candidate for each that changed, with who decided what."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.index_file = self.folder / 'index.json'

    def _index(self) -> dict[str, Any]:
        try:
            return json.loads(self.index_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def _save(self, index: dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.index_file.write_text(json.dumps(index, indent=1), encoding='utf-8')

    @staticmethod
    def key(page: str, viewport: str) -> str:
        slug = re.sub(r'[^\w.-]+', '_', page).strip('_') or 'home'
        return f'{viewport}/{slug}'

    def picture(self, key: str, which: str = APPROVED) -> bytes | None:
        path = self.folder / f'{key}.{which}.png'
        return path.read_bytes() if path.is_file() else None

    def keep(self, key: str, png: bytes, which: str, build: str = '', change: float = 0.0) -> None:
        path = self.folder / f'{key}.{which}.png'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png)
        index = self._index()
        entry = index.setdefault(key, {})
        entry[which] = {'at': datetime.now(UTC).isoformat(timespec='seconds'), 'build': build, 'change': change}
        self._save(index)

    def decide(self, key: str, approve: bool, by: str = '') -> bool:
        """A person's call on a candidate: approved, it becomes the baseline; rejected, it is dropped and the change stays a fault."""
        candidate = self.folder / f'{key}.{CANDIDATE}.png'
        if not candidate.is_file():
            return False
        index = self._index()
        entry = index.setdefault(key, {})
        if approve:
            candidate.replace(self.folder / f'{key}.{APPROVED}.png')
            entry[APPROVED] = {**entry.pop(CANDIDATE, {}), 'approved_by': by}
        else:
            candidate.unlink()
            entry['rejected'] = {**entry.pop(CANDIDATE, {}), 'rejected_by': by}
        self._save(index)
        return True

    def candidates(self) -> list[dict[str, Any]]:
        return [{'key': key, **entry[CANDIDATE]} for key, entry in self._index().items() if CANDIDATE in entry]


async def look(driver, page: str, baselines: Baselines, viewports: dict[str, tuple[int, int]] | None = None, build: str = '',
               threshold: float = THRESHOLD, keep: bool = True) -> tuple[list[Fault], str]:
    """Each viewport's picture against its baseline. The first becomes the baseline; one that changed is kept as a candidate.
    With keep off (the second look that confirms a fault), nothing is written."""
    faults, read = [], False
    broken = await driver.broken_images() if hasattr(driver, 'broken_images') else None
    if broken:
        shown = ', '.join(b['src'].rsplit('/', 1)[-1][:60] for b in broken[:5])
        faults.append(Fault(KIND, 'broken-image', 'high' if len(broken) > 1 else 'medium', page,
                            f"{len(broken)} picture{'s' if len(broken) > 1 else ''} did not load",
                            f"Shown but empty: {shown}{' and more' if len(broken) > 5 else ''}", '', len(broken)))
    read = broken is not None
    if hasattr(driver, 'read_page'):
        wrong = misspelled([component_name(c) for c in (await driver.read_page()).controls])
        if wrong:
            faults.append(Fault(KIND, 'misspelled-label', 'low', page, f'A label is misspelled: {wrong[0][0]}',
                                '; '.join(f'"{w}" (meant "{m}"?)' for w, m in wrong[:5]), '', len(wrong)))
    for name, (width, height) in (viewports or VIEWPORTS).items():
        taken = await driver.screen_picture(width, height)
        if taken is None:
            continue
        read = True
        png, masks = taken
        key = Baselines.key(page, name)
        baseline = baselines.picture(key)
        if baseline is None:
            if keep:
                baselines.keep(key, png, APPROVED, build)
            continue
        share, box = difference(baseline, png, masks)
        if share > threshold:
            faults.append(Fault(KIND, 'looks-changed', 'medium', page, f'Looks different at {name} size',
                                f'{share:.1%} of the {name} picture ({width}x{height}) changed, around {box}; baseline {key}', f'Baseline {key}'))
            if keep:
                baselines.keep(key, png, CANDIDATE, build, share)
    return faults, 'picture' if read else 'none'
