"""A flow learned on one record, like a product the site has since deleted, runs on a record that is there now."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from qa_agents.functional.runner import browser_factory
from qa_agents.learning_agent.learning_memory import LearningMemory, flow_id_of

ADD = [{'component': 'component:button:add to cart:', 'name': 'Add to cart', 'value': '', 'action': ''}]
LIVE = '01KB2DRXM6763HQFSDXES700'


def test_a_flow_on_a_deleted_record_runs_on_one_that_is_there(tmp_path):
    added: list[str] = []

    class Shop(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith('/added/'):
                added.append(self.path.split('?')[0].rsplit('/', 1)[-1])
                body = '<p>Added</p>'
            elif self.path == f'/product/{LIVE}':
                body = f'<h1>Pliers</h1><form action="/added/{LIVE}"><button>Add to cart</button></form>'
            elif self.path.startswith('/product/'):
                body = '<h1>Shop</h1><p>Related products</p>'  # a deleted record: the page opens, empty
            else:
                body = f'<h1>Shop</h1><a href="/product/{LIVE}">Pliers</a>'
            data = f'<!doctype html><title>Shop</title><body>{body}</body>'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Shop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    memory = LearningMemory(tmp_path, '127.0.0.1')
    learned_at = url + 'product/01M9JXB06ADAE59F7Z8QK75TED'
    memory.add_flow(learned_at, 'Add the product to the cart', 5, ADD, 'llm')

    async def run() -> None:
        agent, browser, close = await browser_factory(url, memory, tmp_path, tmp_path / 'run', headless=True)()
        try:
            await browser.open_url(url)
            await agent.run_flows([flow_id_of(learned_at, ADD)])
        finally:
            await close()

    try:
        asyncio.run(run())
        assert set(added) == {LIVE}  # the page it goes to may be read again
    finally:
        server.shutdown()
        memory.close()
