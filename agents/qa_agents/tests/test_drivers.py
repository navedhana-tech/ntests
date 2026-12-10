

def test_actions_keep_the_pace_asked_for_on_a_site_somebody_else_runs(monkeypatch):
    import asyncio
    import time

    from qa_agents.drivers.base import Driver

    class Paced(Driver):
        platform = 'test'

        async def gate(self, action):
            return None

        async def _act(self, action):
            return time.monotonic()

        def capabilities(self): ...
        def signals(self): return {}
        async def screenshot(self): return None
        async def sign_out(self): ...
        async def close(self): ...
        async def observe(self): ...
        async def open(self, url): ...

    driver = Paced.__new__(Paced)
    monkeypatch.setenv('QA_PACE_SECONDS', '0.3')

    async def twice():
        return [await driver.act(None), await driver.act(None)]

    first, second = asyncio.run(twice())
    assert second - first >= 0.28
    monkeypatch.setenv('QA_PACE_SECONDS', '0')
    first, second = asyncio.run(twice())
    assert second - first < 0.1, 'no pace, no wait'
