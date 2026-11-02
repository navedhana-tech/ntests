"""A run must never start against a model that doesn't answer: checked fast, a local server started, a hosted one reported."""

from __future__ import annotations

import http.server
import threading

import pytest

from browser_use.agents import llm_readiness
from browser_use.agents.llm_readiness import LlmNotReady, ensure_llm_ready, llm_answers


class _Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path in ('/health', '/v1/models') else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


def _server():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f'http://127.0.0.1:{server.server_address[1]}/v1'


def _free_port_url():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Health)
    url = f'http://127.0.0.1:{server.server_address[1]}/v1'
    server.server_close()
    return url


def test_a_server_that_answers_is_ready_at_once():
    server, url = _server()
    try:
        assert llm_answers(url)
        ensure_llm_ready(url)
    finally:
        server.shutdown()


def test_a_local_server_that_is_down_is_reported_when_it_may_not_be_started():
    with pytest.raises(LlmNotReady, match='start_llm.ps1'):
        ensure_llm_ready(_free_port_url(), start=False)


def test_a_hosted_model_that_does_not_answer_is_reported_and_never_started(monkeypatch):
    monkeypatch.setattr(llm_readiness.subprocess, 'run', lambda *a, **k: pytest.fail('nothing to start for a hosted model'))
    with pytest.raises(LlmNotReady, match='LOCAL_LLM_API_KEY'):
        ensure_llm_ready('http://192.0.2.1:9/v1')  # a reserved address nothing answers on


def test_a_local_server_that_is_down_is_started_and_waited_for(monkeypatch):
    url = _free_port_url()
    port = int(url.split(':')[2].split('/')[0])
    started = []

    def start(command, **_):
        started.append(command)
        server = http.server.ThreadingHTTPServer(('127.0.0.1', port), _Health)  # what start_llm.ps1 would bring up
        threading.Thread(target=server.serve_forever, daemon=True).start()

    monkeypatch.setattr(llm_readiness.sys, 'platform', 'win32')
    monkeypatch.setattr(llm_readiness.subprocess, 'run', start)
    ensure_llm_ready(url)
    assert started and str(llm_readiness.START_SCRIPT) in started[0]
