"""
Pre-written guidance for kinds of pages and questions, kept as small files in prompt_library/ so people can
review and version them. Each says which page features it applies to, and the fitting ones are attached to the
LLM's context. Guidance helps the LLM plan. The rules that must hold are enforced in code, in drivers/base.py (the gate) and drivers/web.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

LIBRARY_DIR = Path(__file__).parent / 'prompt_library'
MAX_PROMPTS_ATTACHED = 3
MAX_GUIDANCE_CHARACTERS = 1200  # about 300 tokens, as a small model also needs room for the page itself


@dataclass
class LibraryPrompt:
    id: str
    version: int
    question: str
    applies_when: set[str]
    priority: int
    text: str


def _parse(path: Path) -> LibraryPrompt:
    raw = path.read_text(encoding='utf-8').replace('\r\n', '\n')
    if not raw.startswith('---\n') or '\n---\n' not in raw:
        raise ValueError(f'{path.name} needs a header between --- lines')
    header, text = raw[4:].split('\n---\n', 1)
    fields = dict(line.split(':', 1) for line in header.splitlines() if ':' in line)
    return LibraryPrompt(
        id=fields['id'].strip(), version=int(fields['version']), question=fields.get('question', 'understand_page').strip(),
        applies_when={word.strip() for word in fields['applies_when'].split(',') if word.strip()}, priority=int(fields['priority']), text=' '.join(text.split()),
    )


def load_library(directory: Path = LIBRARY_DIR) -> list[LibraryPrompt]:
    return [_parse(path) for path in sorted(directory.rglob('*.md'))]


def guidance_for(library: list[LibraryPrompt], question: str, features: set[str]) -> list[LibraryPrompt]:
    """The most specific fitting prompts, within the size limit. A prompt fits only if the page has all it asks for."""
    fitting = [p for p in library if p.question == question and p.applies_when <= features]
    fitting.sort(key=lambda p: (-p.priority, -len(p.applies_when), p.id))
    chosen: list[LibraryPrompt] = []
    used = 0
    for prompt in fitting:
        if len(chosen) < MAX_PROMPTS_ATTACHED and used + len(prompt.text) <= MAX_GUIDANCE_CHARACTERS:
            chosen.append(prompt)
            used += len(prompt.text)
    return chosen
