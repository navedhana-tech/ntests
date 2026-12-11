"""The backend over HTTP on 127.0.0.1: what the desktop window talks to, and `ntests serve` for the screens in a browser
during development and for other tools.

POST /api/<command> with the arguments as JSON answers `{"ok": value}` or `{"error": {code, message}}`.
GET /api/events streams run updates as server-sent events.
Any other GET is a file of the built screens, when given a folder of them (the desktop app).

Every API request must carry the token made at start (`X-Ntests: <token>`, or `?token=<token>` for the event stream, which
a browser's EventSource can't add headers to), so other programs on this machine can't drive it. Browsers must also come
from an allowed origin: the custom header forces a preflight, refused for any other origin."""

from __future__ import annotations

import hmac
import json
import mimetypes
import queue
import secrets as random
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ntests import Error, account, api, paths, plans
from ntests.runner import Update, update_wire

# Windows can map these from its registry to the wrong types, which a browser then refuses to run
for _kind, _ending in (('text/javascript', '.js'), ('text/css', '.css'), ('image/svg+xml', '.svg'), ('font/woff2', '.woff2')):
    mimetypes.add_type(_kind, _ending)
KEEP_ALIVE = 15  # seconds between comments on the event stream, which keep it open and find a closed one


def new_token() -> str:
    """32 random hex characters from the operating system."""
    return random.token_hex(16)


class Backend:
    """The server and the run updates it streams to every page listening."""

    def __init__(self, port: int, token: str | None = None, allowed: list[str] | None = None, screens: Path | None = None,
                 extra: dict[str, Callable] | None = None):
        self.token = token or new_token()
        self.screens = screens
        self.extra = extra or {}  # commands only the desktop window has, like showing itself
        self._subscribers: list[queue.Queue] = []
        self._lock = threading.Lock()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', port), _handler(self))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}'
        # The screens served here call from this origin
        self.allowed = list(allowed or []) + ([self.url] if screens else [])
        self.listeners: list[Callable[[Update], None]] = []

    def publish(self, update: Update) -> None:
        """Hands a run update to every page listening, and to the listeners added (like desktop notifications)."""
        text = json.dumps(update_wire(update), ensure_ascii=False)
        with self._lock:
            for q in self._subscribers:
                q.put(text)
        for listener in self.listeners:
            listener(update)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.remove(q)

    def start(self, scheduler: bool = True) -> None:
        """Serves in the background; scheduled plans start while it runs."""
        if scheduler:
            plans.run_scheduler(paths.app_db(), self.publish)
            account.start_background()  # heartbeat and licence check, only once signed in to an ntests server
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.httpd.shutdown()

    def carries_token(self, header: str | None, query: str) -> bool:
        given = [header or '', *parse_qs(query).get('token', [])]
        return any(hmac.compare_digest(t.encode(), self.token.encode()) for t in given if t)


def _handler(backend: Backend):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_):  # quiet: a run's lines are the log worth reading
            pass

        def _cors(self) -> list[tuple[str, str]] | None:
            """The CORS headers for an allowed origin, [] for none given, None for one that isn't allowed."""
            origin = self.headers.get('Origin')
            if origin is None:
                return []
            if origin not in backend.allowed:
                return None
            return [('Access-Control-Allow-Origin', origin), ('Access-Control-Allow-Headers', 'Content-Type, X-Ntests'),
                    ('Access-Control-Allow-Methods', 'GET, POST'), ('Vary', 'Origin')]

        def _send(self, status: int, body: bytes, kind: str = 'application/json', headers: list | None = None) -> None:
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            for name, value in headers or []:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status: int, code: str, message: str, headers=None) -> None:
            self._send(status, json.dumps({'error': {'code': code, 'message': message}}).encode(), headers=headers)

        def _gate(self) -> list | None:
            """The CORS headers when the request may go on; None after refusing it."""
            cors = self._cors()
            if cors is None:
                self._error(403, 'forbidden', 'Origin not allowed')
                return None
            url = urlsplit(self.path)
            if not backend.carries_token(self.headers.get('X-Ntests'), url.query):
                self._error(401, 'unauthorized', 'Send the token ntests serve printed, as X-Ntests: <token>', cors)
                return None
            return cors

        def do_OPTIONS(self):
            cors = self._cors()
            self._send(204 if cors is not None else 403, b'', headers=cors or [])

        def do_GET(self):
            path = urlsplit(self.path).path
            if not path.startswith('/api/'):
                return self._screen(path)
            cors = self._gate()
            if cors is None:
                return
            if path != '/api/events':
                return self._error(404, 'not_found', 'POST /api/<command>', cors)
            self._stream(cors)

        def do_POST(self):
            cors = self._gate()
            if cors is None:
                return
            path = urlsplit(self.path).path
            if not path.startswith('/api/'):
                return self._error(404, 'not_found', 'POST /api/<command>', cors)
            command = path.removeprefix('/api/')
            length = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(length).decode('utf-8', errors='replace') if length else ''
            try:
                args = json.loads(body) if body.strip() else {}
            except ValueError:
                args = {}
            try:
                if command in backend.extra:
                    value = backend.extra[command](args)
                else:
                    value = api.dispatch(command, args, backend.publish)
                status, out = 200, {'ok': value}
            except Error as e:
                status, out = (404 if e.code == 'not_found' else 400), {'error': e.wire()}
            except Exception as e:
                status, out = 500, {'error': {'code': 'internal', 'message': str(e)}}
            self._send(status, json.dumps(out, ensure_ascii=False).encode('utf-8'), headers=cors)

        def _stream(self, cors: list) -> None:
            """Run updates, flushed one by one, until the page goes away."""
            self.send_response(200)
            for name, value in [('Content-Type', 'text/event-stream'), ('Cache-Control', 'no-cache'), ('Connection', 'keep-alive'), *cors]:
                self.send_header(name, value)
            self.end_headers()
            self.close_connection = True
            updates = backend.subscribe()
            try:
                while True:
                    try:
                        chunk = f'data: {updates.get(timeout=KEEP_ALIVE)}\n\n'
                    except queue.Empty:
                        chunk = ': keep-alive\n\n'
                    self.wfile.write(chunk.encode('utf-8'))
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                backend.unsubscribe(updates)

        def _screen(self, path: str) -> None:
            """A file of the built screens; any other address is the app's page, which routes it itself."""
            if backend.screens is None:
                return self._error(404, 'not_found', 'POST /api/<command>')
            root = backend.screens.resolve()
            wanted = (root / path.lstrip('/')).resolve()
            if not wanted.is_relative_to(root) or not wanted.is_file():
                wanted = root / 'index.html'
            kind = mimetypes.guess_type(wanted.name)[0] or 'application/octet-stream'
            self._send(200, wanted.read_bytes(), kind, [('Cache-Control', 'no-cache')])

    return Handler
