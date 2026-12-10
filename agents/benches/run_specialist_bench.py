"""
Score each specialist on the specialist site: a clean round, where anything found is a false alarm, then a round with its
faults planted, where each must be found. No learning first: the screens are the site's pages, so the score is the
specialist's own.

    python benches/run_specialist_bench.py --only accessibility --headless
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from qa_agents.paths import DATA_HOME
from qa_agents.specialists import accessibility, performance, security, visual
from qa_agents.specialists.base import Screen
from qa_agents.specialists.runner import audit
from qa_agents.tests.specialist_site import FAULTS, PAGES, USERS, SpecialistSite

SPECIALISTS = ('accessibility', 'speed', 'visual', 'security')


async def driver_for(url: str, headless: bool, folder: Path):
    from qa_agents.drivers.web import start_web_driver
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate

    parts = urlsplit(url)
    gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=[parts.hostname], allow_custom_ports=True, allow_credentials=True))
    return await start_web_driver(url, gate, headless=headless, files_dir=folder, downloads_path=folder / 'downloads')


async def one_round(kind: str, site: SpecialistSite, headless: bool, folder: Path) -> list:
    screens = [Screen(site.url.rstrip('/') + p, p, 'P0' if p in ('/', '/signup') else 'P1') for p in PAGES]
    driver = await driver_for(site.url, headless, folder)
    try:
        if kind == 'accessibility':
            faults, gaps = await audit(driver, screens, lambda d, s: accessibility.look(d, s.page), accessibility.CHECKED, say=lambda t: print(t))
        elif kind == 'speed':
            faults, gaps = await audit(driver, screens, lambda d, s: performance.look(d, s.page), performance.CHECKED, say=lambda t: print(t))
        elif kind == 'visual':
            looked: set[str] = set()

            def look(d, s):  # the second look at a screen confirms: it keeps no picture
                first = s.page not in looked
                looked.add(s.page)
                return visual.look(d, s.page, visual.Baselines(folder / 'baselines'), keep=first)
            faults, gaps = await audit(driver, screens, look, visual.CHECKED, say=lambda t: print(t))
        elif kind == 'security':
            fields: set[tuple[str, str]] = set()
            faults, gaps = await audit(driver, screens, lambda d, s: security.look(d, s.page, fields), security.CHECKED, say=lambda t: print(t))
            faults = security.site_wide(faults)
            # The bench site is a test environment of ours, so the probes are allowed here
            accounts = [{'sign_in': '/api/login', 'body': {'email': email, 'password': password}} for email, (password, _id) in USERS.items()]
            probed, probe_gaps = await security.probe(site.url, sorted(fields), ['/api/staff/{id}'], accounts)
            print(f"  probes: {len(fields)} address fields, 1 record address: {', '.join(f'{f.page} {f.rule}' for f in probed) or 'nothing found'}")
            faults, gaps = faults + probed, gaps + probe_gaps
    finally:
        await driver.close()
    for gap in gaps:
        print(f'  gap: {gap}')
    return faults


async def main() -> int:
    parser = argparse.ArgumentParser(description='Score the specialists on planted faults, with a clean round for false alarms.')
    parser.add_argument('--only', default=','.join(SPECIALISTS))
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--label', default='')
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix='specialist_bench_'))
    rows, scores = [], {}
    for kind in [k for k in args.only.split(',') if k]:
        planted = [f for f in FAULTS.values() if f.specialist == kind]
        if kind == 'visual':  # the pictures the clean site gives become the baselines
            print(f'\n=== {kind}: baseline round ===')
            site = SpecialistSite()
            site.start()
            try:
                await one_round(kind, site, args.headless, folder)
            finally:
                site.stop()
        print(f'\n=== {kind}: clean round ===')
        site = SpecialistSite()
        site.start()
        try:
            false_alarms = await one_round(kind, site, args.headless, folder)
        finally:
            site.stop()
        print(f'\n=== {kind}: {len(planted)} faults planted ===')
        site = SpecialistSite({f.name for f in planted})
        site.start()
        try:
            found = await one_round(kind, site, args.headless, folder)
        finally:
            site.stop()
        caught = {p.name: next((f for f in found if f.page == p.page and f.rule in p.rules), None) for p in planted}
        # Found with the faults planted but not one of them, and not found in the clean round either: a false alarm too
        extra = [f for f in found if not any(f.page == p.page and f.rule in p.rules for p in planted) and f.key not in {a.key for a in false_alarms}]
        alarms = [*false_alarms, *extra]
        for name, fault in caught.items():
            rows.append((kind, name, fault.rule if fault else '-'))
        scores[kind] = {'found': sum(1 for f in caught.values() if f), 'planted': len(planted), 'false_alarms': len(alarms),
                        'alarms': [f'{f.page} {f.rule}: {f.evidence[:80]}' for f in alarms]}
    print('\n Specialist     | fault                | found by')
    for kind, name, rule in rows:
        print(f' {kind:14} | {name:20} | {rule}')
    for kind, s in scores.items():
        print(f"{kind.capitalize()}: found {s['found']} of {s['planted']}; {s['false_alarms']} false alarms")
        for alarm in s['alarms']:
            print(f'  false alarm: {alarm}')
    out = DATA_HOME / 'specialist_bench_results.jsonl'
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'label': args.label, 'scores': scores, 'rows': rows}) + '\n')
    print(f'Saved to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
