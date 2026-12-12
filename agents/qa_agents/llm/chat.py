"""The agents' model client: an OpenAI-compatible chat endpoint (the local llama-server, or a hosted model), asked for an
answer in a pydantic model's shape. It replaces browser-use's ChatOpenAI and sends what that sent for our calls: the same
parameters (its frequency_penalty of 0.3 included), the schema shaped by the same SchemaOptimizer (schema.py), and the reply
read with the same tolerance for code fences and small JSON slips, so the model's answers don't change with the move
(docs/PLAYWRIGHT-MIGRATION.md, phase 5)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, TypeVar

from openai import AsyncOpenAI
from pydantic import BaseModel

from qa_agents.llm.schema import SchemaOptimizer

T = TypeVar('T', bound=BaseModel)


@dataclass
class UserMessage:
    """What the agent says: text, or a list of OpenAI content parts (text and image_url)."""

    content: str | list[dict[str, Any]]


def text_and_image(text: str, png_base64: str) -> list[dict[str, Any]]:
    return [{'type': 'text', 'text': text}, {'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{png_base64}', 'detail': 'auto'}}]


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class Reply:
    completion: Any
    usage: Usage | None = None
    stop_reason: str | None = None


@dataclass
class ChatModel:
    model: str
    base_url: str
    api_key: str = 'not-needed'
    temperature: float | None = 0.0
    frequency_penalty: float | None = 0.3  # browser-use's default, kept so answers don't shift
    seed: int | None = None
    max_completion_tokens: int | None = 1024
    timeout: float | None = 120
    max_retries: int = 1
    extra_body: dict[str, Any] | None = None  # server-specific fields, like llama-server's chat_template_kwargs
    _client: AsyncOpenAI | None = field(default=None, repr=False)

    @property
    def name(self) -> str:
        return self.model

    def client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout, max_retries=self.max_retries)
        return self._client

    async def ainvoke(self, messages: list[UserMessage], output_format: type[T] | None = None) -> Reply:
        """The model's reply: text, or with output_format an instance of it, the server held to its schema."""
        params: dict[str, Any] = {k: v for k, v in (('temperature', self.temperature), ('frequency_penalty', self.frequency_penalty),
                                                    ('max_completion_tokens', self.max_completion_tokens), ('seed', self.seed),
                                                    ('extra_body', self.extra_body)) if v is not None}
        if output_format is not None:
            params['response_format'] = {'type': 'json_schema', 'json_schema': {
                'name': 'agent_output', 'strict': True, 'schema': SchemaOptimizer.create_optimized_json_schema(output_format)}}
        sent: Any = [{'role': 'user', 'content': m.content} for m in messages]  # OpenAI's own message types, as plain dicts
        response = await self.client().chat.completions.create(model=self.model, messages=sent, **params)
        if not response.choices:
            raise RuntimeError(f'{self.base_url} gave no choices: is it an OpenAI-compatible /v1/chat/completions?')
        choice = response.choices[0]
        usage = Usage(response.usage.prompt_tokens, response.usage.completion_tokens) if response.usage is not None else None
        text = choice.message.content
        if output_format is None:
            return Reply(text or '', usage, choice.finish_reason)
        if text is None:
            raise RuntimeError('the model gave no answer to read')
        return Reply(parse_answer(text, output_format), usage, choice.finish_reason)


def parse_answer(text: str, output_format: type[T]) -> T:
    """The answer in its schema, read as browser-use read it: out of a code fence, the JSON part of what is around it, and with
    a small model's slips mended (a trailing comma, brackets left open when it ran out of tokens)."""
    content = text.strip()
    if content.startswith('```json') and content.endswith('```'):
        content = content[7:-3].strip()
    elif content.startswith('```') and content.endswith('```'):
        content = content[3:-3].strip()
    found = re.search(r'(\{[\s\S]*\}|\[[\s\S]*\])', content)
    raw = found.group(1) if found else content
    try:
        try:
            data = json.loads(raw)
        except Exception:
            data = json.loads(_repair_json(raw))
        if isinstance(data, dict) and 'thinking' in data and 'thinking' not in output_format.model_fields:
            del data['thinking']
        raw = json.dumps(data)
    except Exception:
        pass
    try:
        return output_format.model_validate_json(raw)
    except Exception:
        try:
            return output_format.model_validate_json(_repair_json(content))
        except Exception:
            return output_format.model_validate_json(content)


def _repair_json(s: str) -> str:
    s = s.strip()
    s = re.sub(r'[\s,]+\]\s*$', ']}', s)  # "\n}]" for "\n}}"
    s = re.sub(r',\s*([}\]])', r'\1', s)  # a trailing comma
    open_braces, open_brackets = s.count('{') - s.count('}'), s.count('[') - s.count(']')
    if s.count('"') % 2 == 1:  # cut off inside a string
        s += '"'
    return s + ']' * max(open_brackets, 0) + '}' * max(open_braces, 0)
