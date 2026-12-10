"""
The API driver: the contract over HTTP. Its "screens" are the site's endpoints, from the learned API catalog or an OpenAPI
file; acting sends one request; its signals are the answers and their timings. Every request passes the same safety gate
as the browser's page loads: the same host only, an address a link could open. A DELETE needs the project's leave, and any
write needs forms to be allowed.
"""

from __future__ import annotations

import asyncio
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urljoin, urlsplit

from qa_agents.drivers.base import Action, ActionResult, Capabilities, Control, Driver, Screen
from qa_agents.exploration.safety import SafetyDecisionStatus

WRITES = ('POST', 'PUT', 'PATCH')
ANSWER_KEPT = 4000  # characters of each answer kept in the signals


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a redirect is an answer to judge, like one to the sign-in page


class ApiDriver(Driver):
    platform = 'api'

    def __init__(self, base_url: str, gate: Any, endpoints: list[dict[str, Any]], allow_writes: bool = False, allow_delete: bool = False,
                 headers: dict[str, str] | None = None, timeout: float = 15):
        self.base_url, self.safety_gate, self.endpoints = base_url, gate, endpoints
        self.allow_forms, self.allow_delete, self.timeout = allow_writes, allow_delete, timeout
        self.headers = dict(headers or {})
        self.cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies), _NoRedirect)
        self.where, self.last = base_url, {}
        self.calls: list[dict[str, Any]] = []
        self.seconds: dict[str, float] = {}

    # The contract
    async def open(self, target: str) -> ActionResult:
        return await self.act(Action('send', {'method': 'GET', 'path': target}, '', self.where))

    async def observe(self) -> Screen:
        controls = [Control(f"{e['method']} {e['route']}", 'link' if e['method'] == 'GET' else 'button', f"{e['method']} {e['route']}",
                            attributes={k: e.get(k) for k in ('method', 'route', 'request', 'response', 'sent_as')}) for e in self.endpoints]
        last = self.last
        title = f"{last.get('method', '')} {last.get('path', '')} {last.get('status', '')}".strip()
        return Screen(self.where, title, str(last.get('answer') or ''), controls, details={'api_calls': list(self.calls)})

    async def gate(self, action: Action) -> ActionResult | None:
        """The safety gate on a request: judged as a link to its address, as the browser's page loads are. A DELETE only with
        the project's leave; a write only where forms may be sent."""
        target = action.target or {}
        method, url = str(target.get('method') or 'GET').upper(), urljoin(self.base_url, str(target.get('path') or '/'))
        decision = self._judge_as_link(url, url)
        if decision.decision != SafetyDecisionStatus.ALLOWED:
            return ActionResult(False, refused=decision.reason_code)
        if method == 'DELETE' and not self.allow_delete:
            return ActionResult(False, refused='DELETE_NOT_ALLOWED', deferred=True)
        if method in WRITES and not self.allow_forms:
            return ActionResult(False, refused='FORMS_NOT_ALLOWED', deferred=True)
        # QUERY is HTTP's safe read with a body (a search sent as JSON), read-only as GET is
        if method not in ('GET', 'HEAD', 'OPTIONS', 'QUERY', 'DELETE', *WRITES):
            return ActionResult(False, refused='ACTION_NOT_REVIEWED')
        return None

    async def _act(self, action: Action) -> ActionResult:
        target = action.target or {}
        status, answer = await self.send(str(target.get('method') or 'GET').upper(), str(target.get('path') or '/'), action.value or None,
                                         str(target.get('sent_as') or 'application/json'), bool(target.get('signed_out')))
        return ActionResult(status is not None, error='' if status is not None else answer, content=f'{status} {answer}')

    def capabilities(self) -> Capabilities:
        return Capabilities({'send': {'params': ['method', 'path', 'body'], 'needs_control': False}}, ('network', 'timings'))

    def signals(self) -> dict[str, Any]:
        return {'network': list(self.calls), 'timings': dict(self.seconds)}

    async def screenshot(self) -> str | None:
        return None

    async def sign_out(self) -> None:
        self.cookies.clear()
        self.headers.pop('Authorization', None)

    async def storage_state(self) -> dict[str, Any] | None:
        return {'cookies': [{'name': c.name, 'value': c.value} for c in self.cookies], 'origins': []}

    def load_state(self, state: dict[str, Any] | None) -> None:
        """A session from elsewhere, like the browser that signed in: its cookies for this host, sent from now on."""
        host = urlsplit(self.base_url).hostname or ''
        for c in (state or {}).get('cookies') or []:
            domain = str(c.get('domain') or host)
            if domain.lstrip('.') != host and not host.endswith(domain if domain.startswith('.') else '.' + domain):
                continue  # another site's cookie
            self.cookies.set_cookie(http.cookiejar.Cookie(
                0, str(c['name']), str(c['value']), None, False, domain, True, domain.startswith('.'), str(c.get('path') or '/'), True,
                bool(c.get('secure')), None, False, None, None, {}))

    async def session_state(self) -> str:
        return json.dumps(await self.storage_state(), sort_keys=True)

    async def close(self) -> None:
        pass

    # Sending
    async def request(self, method: str, path: str, body: Any = None, sent_as: str = 'application/json', signed_out: bool = False) -> dict[str, Any]:
        """One request through the gate: the call as signals() keeps it, or one with status None and why it was not sent."""
        text = body if isinstance(body, str) or body is None else (json.dumps(body) if 'json' in sent_as else _form(body))
        result = await self.act(Action('send', {'method': method, 'path': path, 'sent_as': sent_as, 'signed_out': signed_out}, text or '', self.where))
        if result.refused:
            return {'method': method, 'path': path, 'status': None, 'answer': '', 'refused': result.refused}
        return self.calls[-1]

    async def send(self, method: str, path: str, body: str | None, sent_as: str, signed_out: bool = False) -> tuple[int | None, str]:
        url = urljoin(self.base_url, path)
        headers = {'Accept': 'application/json', **({} if signed_out else self.headers)}
        if body is not None:
            headers['Content-Type'] = sent_as
        request = urllib.request.Request(url, data=body.encode() if body is not None else None, method=method, headers=headers)
        opener = urllib.request.build_opener(_NoRedirect) if signed_out else self._opener  # signed out: no cookies at all
        began = time.perf_counter()
        try:
            response = await asyncio.to_thread(opener.open, request, timeout=self.timeout)
            status, raw, kind, location = response.status, response.read(), response.headers.get('Content-Type', ''), response.headers.get('Location', '')
            answered_by = response.headers
        except urllib.error.HTTPError as e:
            status, raw, kind, location = e.code, e.read(), e.headers.get('Content-Type', ''), e.headers.get('Location', '')
            answered_by = e.headers
        except Exception as e:  # no answer: the environment, not a verdict
            return None, f'{type(e).__name__}: {str(e)[:150]}'
        seconds = time.perf_counter() - began
        self.seconds['send'] = self.seconds.get('send', 0) + seconds
        answer = raw.decode('utf-8', 'replace')
        try:
            data = json.loads(answer) if answer else None
        except ValueError:
            data = None
        self.where = url
        self.last = {'method': method, 'path': urlsplit(url).path, 'url': url, 'status': status, 'answer': answer[:ANSWER_KEPT], 'json': data,
                     'type': kind, 'location': location, 'seconds': round(seconds, 3), 'body': body, 'sent_as': sent_as, 'signed_out': signed_out,
                     'walled': walled(status, dict(answered_by.items()), answer)}
        self.calls = [*self.calls[-199:], self.last]
        if not signed_out and isinstance(data, dict):
            token = next((data[k] for k in ('access_token', 'token', 'jwt') if isinstance(data.get(k), str)), None)
            if token and method in WRITES:  # a sign-in that answers with a token: sent from now on, as the app's own script would
                self.headers['Authorization'] = f'Bearer {token}'
        return status, answer[:300]


# What a bot-protection service in front of a site answers in its place, so the site itself never saw the request
WALL_HEADERS = ('cf-mitigated', 'x-datadome', 'x-sucuri-block', 'x-px-block')
WALL_WORDS = re.compile(r'cloudflare|attention required|just a moment|verify you are human|captcha|access denied.{0,40}(akamai|incapsula|imperva)|ddos-guard', re.I)


def walled(status: int | None, headers: dict[str, str], answer: str) -> str:
    """Why an answer came from a bot wall rather than the site, or ''. A refusal (403, 429, 503) that names one in its headers
    or its page is the wall's: the test was turned away before it reached the site, which is a gap, not the site's fault."""
    if status not in (403, 429, 503):
        return ''
    named = {k.lower(): str(v) for k, v in headers.items()}
    if any(h in named for h in WALL_HEADERS) or 'cloudflare' in named.get('server', '').lower():
        return f"a bot-protection service ({named.get('server') or next(h for h in WALL_HEADERS if h in named)}) refused it"
    found = WALL_WORDS.search(answer[:5000])
    return f'a bot-protection page ({found.group(0)[:30]}) answered instead of the site' if found else ''


def _form(body: dict[str, Any]) -> str:
    from urllib.parse import urlencode
    return urlencode({k: v if isinstance(v, str) else json.dumps(v) for k, v in body.items()})
