from __future__ import annotations

import http.server
import socket
import threading
from typing import Any


import socketserver

class WorkflowHTTPHandler(http.server.BaseHTTPRequestHandler):
    """
    Serves deterministic multi-step workflow pages for real browser testing.
    Supports on-the-fly DOM mutation to test stale knowledge detection.
    """

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def handle(self) -> None:
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass

    def do_GET(self) -> None:
        raw_path = self.path
        path = raw_path.split('?')[0].rstrip('/')
        server: WorkflowTestServer = self.server  # type: ignore

        if path == '/step1':
            self._serve_step1(server.is_mutated)
        elif path == '/step2':
            self._serve_step2()
        elif path == '/step3':
            self._serve_step3()
        elif path in ('', '/', '/home'):
            self._serve_home()
        elif path == '/dynamic':
            self._serve_dynamic()
        elif path == '/menu':
            self._serve_menu()
        elif path == '/dialog':
            self._serve_dialog()
        elif path == '/tabs':
            self._serve_tabs()
        elif path == '/form':
            self._serve_form()
        elif path == '/navigation':
            self._serve_navigation()
        elif path == '/redirect-auth':
            self._serve_redirect_auth()
        elif path == '/redirect-unauth':
            self._serve_redirect_unauth()
        elif path == '/ambiguous':
            self._serve_ambiguous()
        elif path == '/failure':
            self._serve_failure()
        elif path == '/search':
            self._serve_search()
        elif path == '/iframe-test':
            self._serve_iframe_test()
        elif path == '/subresources-test':
            self._serve_subresources_test()
        elif path == '/websocket-test':
            self._serve_websocket_test()
        elif path == '/secret-form':
            self._serve_secret_form()
        elif path == '/disabled-elements':
            self._serve_disabled_elements()
        elif path == '/detached-element':
            self._serve_detached_element()
        elif path == '/reset':
            self._serve_reset()
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not Found")

    def _send_html(self, html: str, status: int = 200) -> None:
        body = html.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)

    def _serve_step1(self, is_mutated: bool) -> None:
        if not is_mutated:
            button_html = '<button id="btn-next-step" onclick="window.location.href=\'/step2\'">Continue to Step 2</button>'
        else:
            button_html = '<button id="btn-mutated-xyz" class="mutated-btn" onclick="window.location.href=\'/step2\'">Continue to Step 2 (Changed)</button>'

        html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Step 1: Introduction</title>
</head>
<body>
    <h1>Workflow Step 1</h1>
    <p id="desc">Welcome to the automated provisioning workflow.</p>
    <div class="action-bar">
        {button_html}
    </div>
</body>
</html>"""
        self._send_html(html)

    def _serve_step2(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Step 2: Configuration</title>
</head>
<body>
    <h1>Workflow Step 2</h1>
    <p id="desc">Configure workflow parameters.</p>
    <div>
        <label for="config-name">Profile Name:</label>
        <input id="config-name" type="text" placeholder="Enter profile" value="Production" />
    </div>
    <div class="action-bar" style="margin-top: 15px;">
        <button id="btn-confirm-step" onclick="window.location.href='/step3'">Confirm Settings</button>
    </div>
</body>
</html>"""
        self._send_html(html)

    def _serve_step3(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Step 3: Complete</title>
</head>
<body>
    <h1 id="workflow-complete">Deployment Succeeded</h1>
    <p id="status-badge">STATUS: OK</p>
    <p>All workflow steps finished successfully.</p>
</body>
</html>"""
        self._send_html(html)

    # -------------------------------------------------------------------------
    # Phase 7 Controlled Test Pages
    # -------------------------------------------------------------------------
    def _serve_home(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Home Dashboard</title>
</head>
<body>
    <h1>System Home Dashboard</h1>
    <div id="status-ind" role="status">Status: Ready</div>
    <button id="btn-update-status" onclick="document.getElementById('status-ind').textContent = 'Status: Active'">Activate Status</button>
    <nav aria-label="Main Navigation">
        <a id="nav-dynamic" href="/dynamic">Dynamic Content</a>
        <a id="nav-menu" href="/menu">Menu Options</a>
        <a id="nav-dialog" href="/dialog">Dialog Modal</a>
        <a id="nav-tabs" href="/tabs">Tabbed Panels</a>
        <a id="nav-form" href="/form">Form Feedback</a>
        <a id="nav-navigation" href="/navigation">Navigation Safety</a>
        <a id="nav-ambiguous" href="/ambiguous">Ambiguous Elements</a>
        <a id="nav-failure" href="/failure">Failure Scenarios</a>
    </nav>
</body>
</html>"""
        self._send_html(html)

    def _serve_dynamic(self) -> None:
        server: WorkflowTestServer = self.server  # type: ignore
        server.request_count += 1
        sec = server.request_count % 60
        clock_str = f"12:{sec:02d}:45 PM"
        iso_str = f"2026-10-26T12:{sec:02d}:00Z"
        import uuid
        uuid_str = str(uuid.uuid4())

        html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Dynamic Health Monitor</title>
</head>
<body>
    <h1>Dynamic Health Monitor</h1>
    <div id="clock">Current Time: {clock_str}</div>
    <div id="timestamp">Updated At: {iso_str}</div>
    <div id="request-id">Request ID: {uuid_str}</div>
    <div id="stable-summary">
        <h2>Cluster Health</h2>
        <p>All core cluster nodes operational. Database replica latency: 3ms. Available capacity: 88%.</p>
    </div>
    <button id="btn-refresh" onclick="location.reload()">Refresh Monitor</button>
</body>
</html>"""
        self._send_html(html)

    def _serve_menu(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Menu Interaction</title>
</head>
<body>
    <h1>Menu Interaction Page</h1>
    <div class="menu-container">
        <button id="btn-menu-trigger" aria-haspopup="true" aria-expanded="false" onclick="toggleMenu()">
            Account Menu
        </button>
        <div id="menu-dropdown" role="menu" style="display: none; border: 1px solid #ccc; padding: 10px; margin-top: 5px;">
            <button role="menuitem" id="menu-item-profile" onclick="selectItem('Profile')">Profile Settings</button>
            <button role="menuitem" id="menu-item-billing" onclick="selectItem('Billing')">Billing Details</button>
            <button role="menuitem" id="menu-item-logout" onclick="selectItem('Logout')">Sign Out</button>
        </div>
    </div>
    <div id="menu-selection">Selected: None</div>
    <script>
        function toggleMenu() {
            var btn = document.getElementById('btn-menu-trigger');
            var menu = document.getElementById('menu-dropdown');
            var isExp = btn.getAttribute('aria-expanded') === 'true';
            btn.setAttribute('aria-expanded', isExp ? 'false' : 'true');
            menu.style.display = isExp ? 'none' : 'block';
        }
        function selectItem(name) {
            document.getElementById('menu-selection').textContent = 'Selected: ' + name;
            toggleMenu();
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_dialog(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Dialog Modal Interaction</title>
</head>
<body>
    <h1>Modal Dialog Interaction</h1>
    <div id="dialog-outcome">Dialog State: Idle</div>
    <button id="btn-open-dialog" onclick="openDialog()">Open Action Dialog</button>
    <div id="dialog-container"></div>
    <script>
        function openDialog() {
            var container = document.getElementById('dialog-container');
            container.innerHTML = '<dialog id="action-dialog" open role="dialog" aria-modal="true" style="display: block; border: 2px solid #333; padding: 20px;">' +
                '<h2 id="dialog-title">Confirm Changes</h2>' +
                '<p>Please review and confirm your operational configuration.</p>' +
                '<button id="btn-dialog-confirm" onclick="confirmDialog()">Confirm Changes</button>' +
                '<button id="btn-dialog-close" onclick="closeDialog()">Cancel</button>' +
                '</dialog>';
            document.getElementById('dialog-outcome').textContent = 'Dialog State: Open';
        }
        function closeDialog() {
            document.getElementById('dialog-container').innerHTML = '';
            document.getElementById('dialog-outcome').textContent = 'Dialog State: Cancelled';
        }
        function confirmDialog() {
            document.getElementById('dialog-container').innerHTML = '';
            document.getElementById('dialog-outcome').textContent = 'Dialog State: Confirmed';
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_tabs(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Tabbed Interface</title>
</head>
<body>
    <h1>Tabbed Panel Explorer</h1>
    <div role="tablist">
        <button role="tab" id="tab-overview" aria-selected="true" onclick="showTab('overview')">Overview</button>
        <button role="tab" id="tab-metrics" aria-selected="false" onclick="showTab('metrics')">Metrics</button>
        <button role="tab" id="tab-logs" aria-selected="false" onclick="showTab('logs')">System Logs</button>
    </div>
    <div id="panel-content" role="tabpanel" style="border: 1px solid #aaa; padding: 15px; margin-top: 10px;">
        <h3 id="panel-heading">Overview Panel</h3>
        <p id="panel-body">Detailed system overview data and configuration parameters.</p>
    </div>
    <script>
        function showTab(name) {
            var tabs = ['overview', 'metrics', 'logs'];
            for (var i = 0; i < tabs.length; i++) {
                var t = tabs[i];
                var el = document.getElementById('tab-' + t);
                if (el) el.setAttribute('aria-selected', t === name ? 'true' : 'false');
            }
            var headings = {
                'overview': 'Overview Panel',
                'metrics': 'Metrics Panel',
                'logs': 'System Logs Panel'
            };
            var bodies = {
                'overview': 'Detailed system overview data and configuration parameters.',
                'metrics': 'Real-time CPU and memory telemetry streaming.',
                'logs': 'Recent system audit and operational log entries.'
            };
            document.getElementById('panel-heading').textContent = headings[name];
            document.getElementById('panel-body').textContent = bodies[name];
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_form(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Feedback Form</title>
</head>
<body>
    <h1>User Feedback Form</h1>
    <form id="feedback-form" onsubmit="event.preventDefault(); submitForm();">
        <div>
            <label for="input-username">Username:</label>
            <input type="text" id="input-username" name="username" placeholder="Your Username" />
        </div>
        <div style="margin-top: 10px;">
            <label for="input-feedback">Feedback:</label>
            <input type="text" id="input-feedback" name="feedback" placeholder="Your Feedback" />
        </div>
        <div style="margin-top: 15px;">
            <button id="btn-submit-feedback" type="submit">Submit Feedback</button>
        </div>
    </form>
    <div id="form-msg" role="status" style="margin-top: 15px; font-weight: bold;"></div>
    <script>
        function submitForm() {
            var u = document.getElementById('input-username').value.trim();
            var msg = document.getElementById('form-msg');
            if (!u) {
                msg.style.color = 'red';
                msg.textContent = 'Validation Error: Username cannot be blank';
            } else {
                msg.style.color = 'green';
                msg.textContent = 'Submission Received: Thank you ' + u;
            }
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_navigation(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Navigation Safety Test</title>
</head>
<body>
    <h1>Navigation Safety Gateway</h1>
    <p>Test various navigation and redirect hop scenarios.</p>
    <div>
        <a id="link-direct-internal" href="/home">Direct Internal Link</a>
    </div>
    <div style="margin-top: 10px;">
        <a id="link-auth-redirect" href="/redirect-auth">Authorized Internal Redirect</a>
    </div>
    <div style="margin-top: 10px;">
        <a id="link-unauth-redirect" href="/redirect-unauth">Unauthorized External Redirect</a>
    </div>
    <div style="margin-top: 10px;">
        <button id="btn-popup-unauth" onclick="window.open('http://unauthorized-destination.test/popup', '_blank')">
            Open External Popup
        </button>
    </div>
    <div style="margin-top: 10px;">
        <button id="btn-js-nav-unauth" onclick="window.location.href='http://unauthorized-destination.test/trap'">
            JS Unauthorized Navigation
        </button>
    </div>
</body>
</html>"""
        self._send_html(html)

    def _serve_redirect_auth(self) -> None:
        self.send_response(302)
        self.send_header('Location', '/home')
        self.end_headers()

    def _serve_redirect_unauth(self) -> None:
        self.send_response(302)
        self.send_header('Location', 'http://unauthorized-destination.test/offsite')
        self.end_headers()

    def _serve_ambiguous(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Ambiguous Target Elements</title>
</head>
<body>
    <h1>Ambiguous Target Resolution</h1>
    <p>Two distinct buttons sharing the same accessible name and tag.</p>
    <div class="item-row" style="margin: 10px 0;">
        <span>Item Alpha</span>
        <button class="btn-detail" onclick="handleClick('Alpha')">View Details</button>
    </div>
    <div class="item-row" style="margin: 10px 0;">
        <span>Item Beta</span>
        <button class="btn-detail" onclick="handleClick('Beta')">View Details</button>
    </div>
    <div id="ambiguous-result">No click yet</div>
    <script>
        function handleClick(item) {
            document.getElementById('ambiguous-result').textContent = 'Clicked: ' + item;
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_failure(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Failure and Recovery Scenarios</title>
</head>
<body>
    <h1 id="failure-heading">Failure and Dynamic Mutation</h1>
    <div id="target-container" style="margin: 10px 0;"></div>
    <button id="btn-load-delayed" onclick="loadDelayed()">Load Delayed Target</button>
    <button id="btn-mutate-page" onclick="mutatePage()">Mutate UI Context</button>
    <div id="mutation-status">Initial State</div>
    <script>
        function loadDelayed() {
            setTimeout(function() {
                var btn = document.createElement('button');
                btn.id = 'btn-delayed-action';
                btn.textContent = 'Delayed Operation';
                btn.onclick = function() {
                    document.getElementById('mutation-status').textContent = 'Delayed Action Executed';
                };
                document.getElementById('target-container').appendChild(btn);
            }, 600);
        }
        function mutatePage() {
            document.getElementById('mutation-status').textContent = 'Page Structure Mutated';
            var h = document.getElementById('failure-heading');
            if (h) h.textContent = 'Mutated Failure Page';
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_search(self) -> None:
        import urllib.parse
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        q = qs.get('q', [''])[0]

        if q.lower() == 'phones':
            items = "<li>iPhone 16 Pro Max</li><li>Google Pixel 9</li><li>Samsung Galaxy S24</li>"
        else:
            items = "<li>Dell XPS 15</li><li>MacBook Pro 16 M3</li><li>Lenovo ThinkPad X1</li>"

        html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Search Catalog: {q}</title>
</head>
<body>
    <h1>Search Results for "{q}"</h1>
    <div id="results-count">Results found: 3</div>
    <ul id="results-list">
        {items}
    </ul>
</body>
</html>"""
        self._send_html(html)

    def _serve_iframe_test(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Iframe Isolation Test</title></head>
<body>
    <h1>Iframe Isolation Test</h1>
    <iframe id="frame-auth" src="/home"></iframe>
    <iframe id="frame-unauth" src="http://unauthorized-destination.test/trap"></iframe>
</body>
</html>"""
        self._send_html(html)

    def _serve_subresources_test(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Subresource Isolation Test</title>
    <script src="http://unauthorized-destination.test/script.js"></script>
    <link rel="stylesheet" href="http://unauthorized-destination.test/style.css" />
</head>
<body>
    <h1>Subresource Isolation Test</h1>
    <img src="http://unauthorized-destination.test/tracker.png" alt="tracker" />
</body>
</html>"""
        self._send_html(html)

    def _serve_websocket_test(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>WebSocket Isolation Test</title></head>
<body>
    <h1>WebSocket Isolation Test</h1>
    <div id="ws-status">Connecting...</div>
    <script>
        try {
            var ws = new WebSocket("ws://unauthorized-destination.test/ws");
            ws.onerror = function() { document.getElementById("ws-status").textContent = "Blocked"; };
        } catch (e) {
            document.getElementById("ws-status").textContent = "Exception";
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_secret_form(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Secrets Audit Form</title></head>
<body>
    <h1>Sensitive Data Audit</h1>
    <form id="secret-form">
        <label for="user-password">Password:</label>
        <input type="password" id="user-password" name="password" value="SuperSecretP@ssword123!" />
        <label for="api-key">API Key:</label>
        <input type="text" id="api-key" name="api_key" value="sk-live-999888777666" />
        <label for="credit-card">Credit Card:</label>
        <input type="text" id="credit-card" name="credit_card" value="4111-2222-3333-4444" />
        <button id="btn-save-secrets" type="button">Save Profile</button>
    </form>
</body>
</html>"""
        self._send_html(html)

    def _serve_disabled_elements(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Disabled Elements Test</title></head>
<body>
    <h1>Disabled Elements Verification</h1>
    <button id="btn-disabled-native" disabled onclick="handleClick('native')">Native Disabled Button</button>
    <button id="btn-aria-disabled" aria-disabled="true" onclick="handleClick('aria')">Aria Disabled Button</button>
    <button id="btn-enabled-active" onclick="handleClick('enabled')">Active Button</button>
    <div id="click-status">None</div>
    <script>
        function handleClick(kind) {
            document.getElementById('click-status').textContent = 'Clicked: ' + kind;
        }
    </script>
</body>
</html>"""
        self._send_html(html)

    def _serve_detached_element(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Detached Element Test</title></head>
<body>
    <h1>Detached Element Verification</h1>
    <div id="container">
        <button id="btn-detach-me" onclick="this.remove()">Detach Me</button>
    </div>
</body>
</html>"""
        self._send_html(html)

    def _serve_reset(self) -> None:
        server: WorkflowTestServer = self.server  # type: ignore
        server.reset()
        body = b'{"status": "ok", "reset": true}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class WorkflowTestServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Multi-threaded HTTP server with toggleable mutation state and Phase 7 test endpoints."""
    daemon_threads = True

    def __init__(self, host: str = '127.0.0.1', port: int = 0):
        super().__init__((host, port), WorkflowHTTPHandler)
        self.is_mutated = False
        self.request_count = 0
        self.form_submissions: list[dict[str, Any]] = []
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()
        host, port = self.server_address
        return f"http://{host}:{port}"

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        if self._thread:
            self._thread.join(timeout=2.0)

    def set_mutated(self, mutated: bool) -> None:
        self.is_mutated = mutated

    def reset(self) -> None:
        self.is_mutated = False
        self.request_count = 0
        self.form_submissions.clear()

    def get_url(self, path: str = '') -> str:
        host, port = self.server_address
        clean_path = '/' + path.lstrip('/') if path else ''
        return f"http://{host}:{port}{clean_path}"


# Backward-compatible and semantic alias
ControlledTestServer = WorkflowTestServer

