"""
A vision model that says where on a picture to click, for a control with no accessibility node, like a button drawn on a canvas.
Pluggable: any server with the OpenAI chat API that takes images. Its address is its own setting, apart from the text model's:

    VISION_LLM_BASE_URL   like http://127.0.0.1:8080/v1 (the local model started with start_llm.ps1 -Vision)
    VISION_LLM_MODEL      optional, the model's name on that server
    VISION_LLM_API_KEY    optional

With none, there is no vision: a control only a picture shows is a coverage gap.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.request
from typing import Protocol

PROMPT = """This picture is part of a web page. Where would a person click to: {target}?
Answer with JSON only: {{"x": <0-1000>, "y": <0-1000>, "found": true}}, where x and y are the point's place across and down the
picture in thousandths of its width and height. If nothing in the picture does that, answer {{"found": false}}."""
NO_VISION_GAP = 'drawn on a canvas, with nothing a screen reader or the agents can read: finding its parts needs a vision model (setting VISION_LLM_BASE_URL)'


class Vision(Protocol):
    def point(self, png: bytes, target: str) -> tuple[float, float] | None:
        """Where to click, as shares (0 to 1) of the picture's width and height, or None."""


def parse_point(answer: str) -> tuple[float, float] | None:
    """The point in a model's answer: JSON with x and y in thousandths, as asked. A model that answers in its own style, like
    a bare "(x, y)" pair, is read too."""
    text = re.sub(r'<think>.*?</think>', '', answer, flags=re.S)
    found = re.search(r'\{[^{}]*\}', text)
    try:
        data = json.loads(found.group(0)) if found else {}
    except ValueError:
        data = {}
    if data.get('found') is False:
        return None
    if 'x' in data and 'y' in data:
        x, y = float(data['x']), float(data['y'])
    elif pair := re.search(r'\(?\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)?', text):
        x, y = float(pair.group(1)), float(pair.group(2))
    else:
        return None
    scale = 1.0 if x <= 1 and y <= 1 else 1000.0
    x, y = x / scale, y / scale
    return (x, y) if 0 <= x <= 1 and 0 <= y <= 1 else None


class OpenAiVision:
    """A vision model behind the OpenAI chat API, like llama.cpp's server with a vision projector (mmproj)."""

    def __init__(self, base_url: str, model: str = '', api_key: str = '', timeout: float = 120):
        self.base_url, self.model, self.api_key, self.timeout = base_url.rstrip('/'), model, api_key, timeout

    def point(self, png: bytes, target: str) -> tuple[float, float] | None:
        body = {'model': self.model or 'vision', 'max_tokens': 200, 'temperature': 0,
                'chat_template_kwargs': {'enable_thinking': False},
                'messages': [{'role': 'user', 'content': [
                    {'type': 'text', 'text': PROMPT.format(target=target[:200])},
                    {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(png).decode()}}]}]}
        headers = {'Content-Type': 'application/json', **({'Authorization': f'Bearer {self.api_key}'} if self.api_key else {})}
        request = urllib.request.Request(f'{self.base_url}/chat/completions', json.dumps(body).encode(), headers)
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            answer = json.loads(response.read())
        return parse_point(str(answer['choices'][0]['message'].get('content') or ''))


def vision_from_env() -> Vision | None:
    url = os.environ.get('VISION_LLM_BASE_URL', '').strip()
    return OpenAiVision(url, os.environ.get('VISION_LLM_MODEL', ''), os.environ.get('VISION_LLM_API_KEY', '')) if url else None
