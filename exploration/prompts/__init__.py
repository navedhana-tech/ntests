from __future__ import annotations

import importlib.resources
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

EXPLORATION_PROMPT_FILENAME = 'system_prompt_exploration.md'


def load_exploration_system_prompt() -> str:
    """
    Loads the dedicated exploration system prompt from exploration/prompts/system_prompt_exploration.md.

    Uses importlib.resources with fallback to relative file path for development environments.
    Raises RuntimeError if the prompt file cannot be located or read.
    """
    # 1. Try packaged resources first
    try:
        with (
            importlib.resources.files('browser_use.exploration.prompts')
            .joinpath(EXPLORATION_PROMPT_FILENAME)
            .open('r', encoding='utf-8') as f
        ):
            content = f.read().strip()
            if content:
                return content
    except Exception as e:
        logger.debug(f"Packaged resource loader failed for {EXPLORATION_PROMPT_FILENAME}: {e}")

    # 2. Try direct filesystem path relative to this file
    prompt_file = Path(__file__).parent / EXPLORATION_PROMPT_FILENAME
    if prompt_file.exists():
        try:
            with open(prompt_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
                if content:
                    return content
        except Exception as e:
            raise RuntimeError(
                f"Failed to read exploration system prompt file at {prompt_file}: {e}"
            ) from e

    raise RuntimeError(
        f"Failed to load exploration system prompt: '{EXPLORATION_PROMPT_FILENAME}' "
        f"not found via package resources or at {prompt_file}"
    )


__all__ = ['load_exploration_system_prompt', 'EXPLORATION_PROMPT_FILENAME']
