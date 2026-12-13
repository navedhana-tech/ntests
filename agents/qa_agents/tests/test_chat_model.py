"""The model client (llm/chat.py) against a fake OpenAI-compatible server: what it sends is what browser-use's ChatOpenAI sent
for our calls (checked byte for byte when it replaced it), and a small model's slips in the reply are mended."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading

from qa_agents.learning_agent.llm_advisor import PageAnswer
from qa_agents.llm.chat import UserMessage, parse_answer, text_and_image
from qa_agents.llm.inference import local_llm


def _serve(reply: str):
    seen: list[dict] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            body = json.dumps({'id': 'x', 'object': 'chat.completion', 'created': 0, 'model': 'm', 'usage': {'prompt_tokens': 5, 'completion_tokens': 7, 'total_tokens': 12},
                               'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': reply}}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f'http://127.0.0.1:{server.server_address[1]}/v1', seen


def test_the_local_model_is_asked_as_before_and_its_answer_read():
    server, url, seen = _serve('```json\n{"purpose": "A shop", "flows": [], "harmful_controls": [],}\n```')
    try:
        reply = asyncio.run(local_llm('m', url, max_tokens=2048).ainvoke([UserMessage(text_and_image('look', 'AAAA'))], output_format=PageAnswer))
    finally:
        server.shutdown()
    assert reply.completion == PageAnswer(purpose='A shop', flows=[], harmful_controls=[]), 'out of its fence, the trailing comma mended'
    assert (reply.usage.prompt_tokens, reply.usage.completion_tokens) == (5, 7)
    sent = seen[0]
    assert {k: sent[k] for k in ('temperature', 'frequency_penalty', 'seed', 'max_completion_tokens')} == {
        'temperature': 0.0, 'frequency_penalty': 0.3, 'seed': 7, 'max_completion_tokens': 2048}
    assert sent['chat_template_kwargs'] == {'enable_thinking': False}, "llama-server's own: thinking off"
    assert sent['response_format']['type'] == 'json_schema' and sent['response_format']['json_schema']['strict'] is True
    assert sent['messages'][0]['content'][1] == {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA', 'detail': 'auto'}}


def test_an_answer_cut_off_by_its_token_budget_is_closed_and_read():
    assert parse_answer('{"purpose": "A shop", "flows": [], "harmful_controls": [', PageAnswer).purpose == 'A shop'
