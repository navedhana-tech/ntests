"""
A made-up password for a site, for prototypes with no test login. One per site, so an account the agent registers can be
signed in to later. It stays in this file's own store: never in the graph, in prompts, or in logs.
"""

from __future__ import annotations

import secrets
from pathlib import Path

FILE_NAME = 'made_up_password.txt'


def made_up_password_for(site_dir: str | Path) -> str:
    path = Path(site_dir) / FILE_NAME
    if path.exists():
        return path.read_text(encoding='utf-8').strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    password = f'Agent-{secrets.token_urlsafe(12)}-1a'  # letters, a capital, digits and a symbol, which most sites require
    path.write_text(password, encoding='utf-8')
    return password
