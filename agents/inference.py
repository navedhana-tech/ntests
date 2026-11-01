"""
How the agents ask a local model for a decision: one call, thinking off, the reply constrained to a
schema by the server, and the answer cached on disk, so a repeated question costs nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from browser_use.llm.messages import UserMessage
from browser_use.llm.openai.chat import ChatOpenAI

logger = logging.getLogger(__name__)
T = TypeVar('T', bound=BaseModel)


def local_llm(model: str | None = None, base_url: str | None = None, max_tokens: int = 1024, timeout: float = 120) -> ChatOpenAI:
    url = base_url or os.getenv('LOCAL_LLM_BASE_URL', 'http://127.0.0.1:8080/v1')
    is_local = '127.0.0.1' in url or 'localhost' in url
    return ChatOpenAI(
        model=model or os.getenv('LOCAL_LLM_MODEL', 'Qwen3.5-4B-Q4_K_M.gguf'),
        base_url=url,
        api_key=os.getenv('LOCAL_LLM_API_KEY', 'not-needed'),
        temperature=0.0,
        seed=7,
        max_completion_tokens=max_tokens,
        timeout=timeout,
        # A hosted model limits tokens per minute and says how long to wait, so waiting is better than losing the answer
        max_retries=1 if is_local else 6,
        # Thinking models otherwise spend the token budget thinking and answer with nothing. This setting is llama-server's own
        extra_body={'chat_template_kwargs': {'enable_thinking': False}} if is_local else None,
    )


class Inference:
    """Structured answers, or None when the model can't give one: callers must have a fallback."""

    def __init__(self, llm: Any, cache_dir: str | Path | None = None):
        self.llm = llm
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.calls = 0
        self.cache_hits = 0
        self.seconds = 0.0

    def _cache_file(self, prompt: str, schema: type[BaseModel]) -> Path | None:
        if not self.cache_dir:
            return None
        key = f"{getattr(self.llm, 'model', '')}|{schema.__name__}|{json.dumps(schema.model_json_schema(), sort_keys=True)}|{prompt}"
        return self.cache_dir / f'{hashlib.sha256(key.encode()).hexdigest()}.json'

    async def ask(self, prompt: str, schema: type[T]) -> T | None:
        cached = self._cache_file(prompt, schema)
        if cached and cached.exists():
            self.cache_hits += 1
            return schema.model_validate_json(cached.read_text(encoding='utf-8'))
        started = time.perf_counter()
        try:
            answer = (await self.llm.ainvoke([UserMessage(content=prompt)], output_format=schema)).completion
        except Exception as e:
            logger.warning(f'The model gave no usable answer: {str(e)[:200]}')
            return None
        finally:
            self.calls += 1
            self.seconds += time.perf_counter() - started
        if cached:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_text(answer.model_dump_json(), encoding='utf-8')
        return answer
