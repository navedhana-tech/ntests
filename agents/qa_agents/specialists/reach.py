"""
`qa audit --only compatibility,mobile,localization`: the known screens and learned flows in other browsers, on a phone and a
tablet, and in other languages. Each needs a browser of its own kind, so each starts its own, through drivers/web_playwright.py.
"""

from __future__ import annotations

from typing import Any

from qa_agents.specialists import compatibility, localization, mobile
from qa_agents.specialists.base import Fault, Screen, confirmed
from qa_agents.specialists.runner import audit

KINDS = ('compatibility', 'mobile', 'localization')
NEXT_STEP = {'compatibility': 'Run "{f.title}" by hand in that browser and read its console: {f.evidence}',
             'mobile': 'Open {f.page} on a phone (or the browser\'s device mode) and look: {f.evidence}',
             'localization': 'Open {f.page} in that language and compare with the first: {f.evidence}'}


def _start(url: str, gate: Any, args: Any, session: Any = None, **kw: Any):
    from qa_agents.drivers.web_playwright import start_playwright_driver

    async def start(**more: Any):
        return await start_playwright_driver(url, gate, headless=not getattr(args, 'watch', False),
                                             storage_state=session if session is not None and session.exists() else None, **{**kw, **more})
    return start


async def run(kind: str, url: str, gate: Any, screens: list[Screen], project: Any, config: dict[str, Any], args: Any, session: Any,
              say: Any = print) -> tuple[list[Fault], list[str], dict[str, Any], list[Screen]]:
    """(faults, gaps, extra for the results, the screens and cases looked at)."""
    start = _start(url, gate, args, session, agent=kind)
    if kind == 'compatibility':
        browsers = [b.strip() for b in (getattr(args, 'browsers', '') or config.get('browsers') or ','.join(compatibility.MATRIX)).split(',') if b.strip()]
        package = _package(project)
        cases, skipped = compatibility.cases_from_package(package, url, set(config.get('p0_flows') or [])) if package else ([], [])
        gaps = [] if package else ['compatibility: nothing is learned yet, so no flow to repeat (qa learn first)']
        gaps += [f'not repeated: {why}' for why in skipped[:10]]
        say(f'  {len(cases)} flows that worked, in {", ".join(compatibility.NAMES.get(b, b) for b in browsers)}')
        ran = await compatibility.run_matrix(lambda b: start(browser=b), cases, browsers, say) if cases else {}
        faults, notes = compatibility.judge(cases, ran, browsers[0])
        gaps += [f'{compatibility.NAMES.get(b, b)}: could not start' for b in browsers if b not in ran and cases]
        looked = [Screen(c.url, c.page, c.priority, ['broken-in-browser']) for c in cases]
        return faults, gaps + notes, {'matrix': {b: {name: ok for name, (ok, _w, _e) in r.items()} for b, r in ran.items()}, 'browsers': browsers}, looked
    if kind == 'mobile':
        faults, gaps = [], []
        for device, profile in mobile.DEVICES.items():
            driver = await start(browser=getattr(args, 'browser', None) or 'chrome', device=profile)
            try:
                found, missed = await audit(driver, [Screen(s.url, s.page, s.priority) for s in screens], mobile.look_as(device), mobile.CHECKED, say)
            finally:
                await driver.close()
            faults, gaps = faults + found, gaps + [f'{device}: {g}' for g in missed]
        for s in screens:
            s.checks = list(mobile.CHECKED)
        return mobile.by_page(faults), gaps, {'devices': list(mobile.DEVICES)}, screens
    locales = {loc: localization.LOCALES.get(loc, '') for loc in (getattr(args, 'locales', '') or ','.join(config.get('locales') or localization.LOCALES)).split(',') if loc}
    first = config.get('language') or localization.REFERENCE[0]
    reference = await start(browser='chrome', locale=first, timezone=localization.REFERENCE[1])
    drivers = {loc: await start(browser='chrome', locale=loc, **({'timezone': zone} if zone else {})) for loc, zone in locales.items()}
    faults, gaps = [], [localization.NOT_JUDGED]
    try:
        for screen in screens:
            looks = []
            for _ in range(2):
                opened = await reference.open_url(screen.url)
                if not opened.succeeded:
                    gaps.append(f'{screen.page}: could not be opened ({(opened.refused or opened.error)[:80]})')
                    break
                before, look = await reference.layout_facts(), []
                for loc, driver in drivers.items():
                    await driver.open_url(screen.url)
                    look += localization.judge(screen.page, before, await driver.layout_facts(), loc)
                looks.append(look)
                if not look:
                    break
            if looks:
                screen.checks = list(localization.CHECKED)
            sure = confirmed(looks[0], looks[1]) if len(looks) == 2 else []
            say(f"  {screen.page}: {len(sure)} found" + (f": {', '.join(f.rule for f in sure)}" if sure else ''))
            faults += sure
    finally:
        for driver in [reference, *drivers.values()]:
            await driver.close()
    return localization.site_wide(faults), gaps, {'locales': [first, *locales]}, screens


def _package(project: Any):
    from qa_agents.learning_agent.knowledge import KnowledgePackage

    return KnowledgePackage(project.knowledge) if (project.knowledge / 'manifest.json').exists() else None
