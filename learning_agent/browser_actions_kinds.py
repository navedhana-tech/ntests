"""What a control takes, from HTML alone."""

from __future__ import annotations

from typing import Any

from browser_use.knowledge.flows import FILLABLE_TYPES_EXCLUDED


def action_kind(control: dict[str, Any]) -> str:
    """What HTML says this control takes. Standard across the web, so true on any site."""
    tag = str(control.get('tag_name') or '').lower()
    kind = str((control.get('attributes') or {}).get('type') or '').lower()
    if tag == 'select':
        return 'select_dropdown'
    if (tag in ('input', 'textarea') and kind not in FILLABLE_TYPES_EXCLUDED) or str(control.get('role') or '').lower() in ('textbox', 'searchbox'):
        return 'input'
    return 'click'
