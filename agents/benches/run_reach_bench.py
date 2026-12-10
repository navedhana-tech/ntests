"""
Score phase 5's testers on the reach site: compatibility across browsers, mobile web on a phone and a tablet, and localization
in German, Arabic and Japanese. Each area has a clean round, where anything found is a false alarm, then a round with its faults
planted, where each must be found.

    python benches/run_reach_bench.py --only compatibility
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit

from qa_agents.paths import DATA_HOME
from qa_agents.specialists import compatibility, localization, mobile
from qa_agents.specialists.base import Screen, confirmed
from qa_agents.specialists.runner import audit
from qa_agents.tests.reach_site import FAULTS, PAGES, ReachSite

AREAS = ('compatibility', 'mobile', 'localization')
ORDER = compatibility.Case('Save the order details', '/order', '', [compatibility.Step('name', 'Ada'), compatibility.Step('place')],
                           calls=[('POST', '/api/details', 200)], priority='P0')


def gate_for(url: str):
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate

    return ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=[urlsplit(url).hostname], allow_custom_ports=True, allow_credentials=True,
                                                    defer_ambiguous_submissions=False))


async def start(url: str, headless: bool, **kw):
    from qa_agents.drivers.web_playwright import start_playwright_driver

    driver = await start_playwright_driver(url, gate_for(url), headless=headless, **kw)
    driver.allow_forms = True  # the bench site is ours
    return driver


async def one_round(area: str, site: ReachSite, headless: bool, browsers: list[str]) -> list:
    url = site.url
    screens = [Screen(url.rstrip('/') + p, p, 'P0' if p in ('/', '/order') else 'P1') for p in PAGES]
    if area == 'compatibility':
        case = compatibility.Case(**{**ORDER.__dict__, 'url': url + 'order'})
        ran = await compatibility.run_matrix(lambda b: start(url, headless, browser=b), [case], browsers)
        faults, notes = compatibility.judge([case], ran, browsers[0])
        for note in notes:
            print(f'  note: {note}')
        return faults
    if area == 'mobile':
        found = []
        for device in mobile.DEVICES:
            driver = await start(url, headless, browser='chrome', device=mobile.DEVICES[device])
            try:
                faults, gaps = await audit(driver, [Screen(s.url, s.page, s.priority) for s in screens], mobile.look_as(device), mobile.CHECKED, say=print)
            finally:
                await driver.close()
            found += faults
        return found
    found = []
    reference = await start(url, headless, browser='chrome', locale=localization.REFERENCE[0], timezone=localization.REFERENCE[1])
    drivers = {loc: await start(url, headless, browser='chrome', locale=loc, timezone=zone) for loc, zone in localization.LOCALES.items()}
    try:
        for screen in screens:
            looks = []
            for _ in range(2):  # a second look confirms
                if not (opened := await reference.open_url(screen.url)).succeeded:
                    print(f'  {screen.page}: not opened ({opened.refused or opened.error})')
                    break
                before = await reference.layout_facts()
                look = []
                for loc, driver in drivers.items():
                    await driver.open_url(screen.url)
                    look += localization.judge(screen.page, before, await driver.layout_facts(), loc)
                looks.append(look)
                if not look:
                    break
            sure = confirmed(looks[0], looks[1]) if len(looks) == 2 else []
            said = ', '.join(f'{f.rule} ({f.title.rsplit(" in ", 1)[-1]})' for f in sure) or 'nothing found'
            print(f'  {screen.page}: {said}')
            found += sure
    finally:
        for driver in [reference, *drivers.values()]:
            await driver.close()
    return localization.site_wide(found)


def main() -> None:
    parser = argparse.ArgumentParser(description='Score compatibility, mobile web and localization on planted faults.')
    parser.add_argument('--only', choices=AREAS)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--browsers', default=','.join(compatibility.MATRIX), help='The matrix, the reference first')
    parser.add_argument('--label', default='')
    args = parser.parse_args()
    browsers = [b.strip() for b in args.browsers.split(',') if b.strip()]
    scores = {}
    for area in [args.only] if args.only else AREAS:
        planted = [f for f in FAULTS.values() if f.area == area]
        print(f'=== {area}: clean round ===')
        site = ReachSite()
        site.start()
        try:
            false_alarms = asyncio.run(one_round(area, site, not args.watch, browsers))
        finally:
            site.stop()
        print(f'=== {area}: {len(planted)} faults planted ===')
        site = ReachSite({p.name for p in planted})
        site.start()
        try:
            found = asyncio.run(one_round(area, site, not args.watch, browsers))
        finally:
            site.stop()
        caught = {p.name: next((f for f in found if f.page == p.page and f.rule in p.rules and p.where.lower() in (f.title + f.standard).lower()), None) for p in planted}
        extra = [f for f in found if not any(f.page == p.page and f.rule in p.rules for p in planted) and f.key not in {a.key for a in false_alarms}]
        alarms = [*false_alarms, *extra]
        for name, fault in caught.items():
            print(f" {area:13} | {name:20} | {fault.rule + ': ' + fault.title if fault else 'MISSED'}")
        scores[area] = {'found': sum(1 for f in caught.values() if f), 'planted': len(planted), 'false_alarms': len(alarms),
                        'missed': [n for n, f in caught.items() if not f], 'alarms': [f'{a.page} {a.rule}: {a.title}' for a in alarms]}
    for area, s in scores.items():
        print(f"{area.capitalize()}: found {s['found']} of {s['planted']}; {s['false_alarms']} false alarms")
        for alarm in s['alarms']:
            print(f'  false alarm: {alarm}')
    out = DATA_HOME / 'reach_bench_results.jsonl'
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'label': args.label, 'browsers': browsers, 'scores': scores}) + '\n')


if __name__ == '__main__':
    main()
