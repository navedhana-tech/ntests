"""Real browser: every page of the sector bench sites is read by both web drivers, and their controls are compared by the key
site memories are kept under (component_id). A site learned through one driver must be recognised through the other
(docs/PLAYWRIGHT-MIGRATION.md, phase 2). A difference fails the test with the page and the keys."""

from __future__ import annotations

import asyncio
from collections import Counter
from urllib.parse import urljoin, urlsplit

import pytest

from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.knowledge.memory_graph import component_id
from qa_agents.learning_agent.tests import sector_sites
from qa_agents.tests.web_drivers import close_browser, driver_on, open_browser

SITES = (sector_sites.ClinicSite, sector_sites.BankSite, sector_sites.BlogSite, sector_sites.NewsSite, sector_sites.PortalSite,
         sector_sites.ShopSite, sector_sites.ChainSite, sector_sites.AdminSite)


async def _read(kind: str, urls: list[str]) -> dict[str, Counter]:
    browser = await open_browser(kind)
    try:
        driver = driver_on(browser, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
        keys = {}
        for url in urls:
            await driver.open_url(url)
            await asyncio.sleep(0.3)
            keys[url] = Counter(component_id(c) for c in (await driver.read_page()).controls)
        return keys
    finally:
        await close_browser(browser)


@pytest.fixture(scope='module')
def readings():
    async def read():
        sites = [sector_sites.RunningSite(site()) for site in SITES]
        try:
            roots = [s.start() for s in sites]
            browser = await open_browser('browser-use')
            urls = list(roots)
            try:
                driver = driver_on(browser, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
                for root in roots:
                    await driver.open_url(root)
                    for control in (await driver.read_page()).controls:
                        href = str((control.get('attributes') or {}).get('href') or '')
                        full = urljoin(root, href)
                        if href and '#' not in href and 'logout' not in href and urlsplit(full).netloc == urlsplit(root).netloc and full not in urls:
                            urls.append(full)
            finally:
                await close_browser(browser)
            return urls, await _read('browser-use', urls), await _read('playwright', urls)
        finally:
            for s in sites:
                s.stop()

    return asyncio.run(read())


def test_both_drivers_read_the_same_controls_on_every_page(readings):
    urls, by_browser_use, by_playwright = readings
    assert len(urls) > 30, 'the bench sites and the pages they link to'
    differences = {}
    for url in urls:
        a, b = by_browser_use[url], by_playwright[url]
        if a != b:
            differences[urlsplit(url).path] = {'only browser-use': sorted(map(str, a - b)), 'only playwright': sorted(map(str, b - a))}
    assert not differences, differences
