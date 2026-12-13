"""`qa audit NAME`: the specialists asked for, each on the screens the learner knows, saved as a run the gate reads."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from qa_agents import events
from qa_agents.specialists import accessibility, performance, reach, security, visual
from qa_agents.specialists.base import Screen, results
from qa_agents.specialists.runner import audit, known_screens

SPECIALISTS = ('accessibility', 'speed', 'visual', 'security', *reach.KINDS)
NEXT_STEP = {'accessibility': 'Check {f.standard} on {f.page} by hand, with a screen reader or the keyboard',
             'speed': 'Open {f.page} with the browser\'s performance panel and find what makes {f.rule} slow: {f.evidence}',
             'visual': 'Compare {f.page} with its baseline. If the change is meant, approve it: qa baselines NAME --approve KEY',
             'security': 'Confirm by hand on {f.page}: {f.evidence}', **reach.NEXT_STEP}


def keyboard_findings(memory_db, website: str) -> dict[str, list[dict[str, Any]]]:
    """What the last keyboard-only run found, by page: the auditor's part that only using the page shows."""
    import sqlite3

    db = sqlite3.connect(memory_db)
    try:
        rows = db.execute('SELECT page, issues FROM page_quality WHERE website = ? ORDER BY run', (website,)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        db.close()
    found: dict[str, list[dict[str, Any]]] = {}
    for page, issues in rows:
        keys = [i for i in json.loads(issues or '[]') if str(i.get('rule', '')).startswith('keyboard')]
        if keys:
            found[page] = keys
    return found


def baselines_of(project: Any) -> visual.Baselines:
    return visual.Baselines(project.dir / 'baselines')


def visual_look(baselines: visual.Baselines, build: str):
    """The visual look for audit(): the first look at a screen keeps its pictures, the second, which confirms, keeps none."""
    looked: set[str] = set()

    def look(driver, screen):
        first = screen.page not in looked
        looked.add(screen.page)
        return visual.look(driver, screen.page, baselines, build=build, keep=first)
    return look


def run_baselines(project: Any, args: argparse.Namespace, say=print) -> int:
    """The candidates waiting for a person's call, or the call: approved, a candidate becomes the baseline."""
    baselines = baselines_of(project)
    key = args.approve or args.reject
    if key:
        if not baselines.decide(key, bool(args.approve), by=args.by or ''):
            say(f'No candidate {key}. See: qa baselines {project.name}')
            return 2
        say(f"{'Approved' if args.approve else 'Rejected'} {key}")
        return 0
    waiting = baselines.candidates()
    for c in waiting:
        say(f"  {c['key']}: {c.get('change', 0):.1%} changed, build {c.get('build') or '-'}, {c.get('at')}")
    say(f'{len(waiting)} candidates waiting' + (f'. Approve one: qa baselines {project.name} --approve KEY' if waiting else ''))
    return 0


def record_addresses(memory_db, website: str) -> list[str]:
    """The learned GET addresses of one record, like /api/staff/{id}: where one account might read another's."""
    import sqlite3

    db = sqlite3.connect(memory_db)
    try:
        return [r[0] for r in db.execute("SELECT route FROM api_endpoints WHERE website = ? AND method = 'GET' AND route LIKE '%{%'", (website,))]
    except sqlite3.Error:
        return []
    finally:
        db.close()


async def run_audit(project: Any, args: argparse.Namespace, say=print) -> int:
    from qa_agents.drivers.web_start import start_web_driver
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
    from qa_agents.learning_agent.run import session_file

    config = project.load()
    url = config['url']
    memory_db = project.dir / 'site_memory.db'
    if not memory_db.exists():
        say(f'Nothing is learned about {project.name} yet: the specialists look at the screens it knows. Run: qa learn {project.name}')
        return 2
    asked = [k.strip() for k in (args.only or ','.join(SPECIALISTS)).split(',') if k.strip()]  # every one, by default
    unknown = [k for k in asked if k not in SPECIALISTS]
    if unknown:
        say(f"No specialist {', '.join(unknown)}. There are: {', '.join(SPECIALISTS)}")
        return 2
    parts = urlsplit(url)
    gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=[parts.hostname], allow_custom_ports=parts.port is not None, allow_credentials=True))
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    session = session_file(project.dir)
    code, total = 0, {}
    for kind in asked:
        run_dir = project.runs_dir / f'{stamp}-{kind}'
        run_dir.mkdir(parents=True, exist_ok=True)
        screens = known_screens(memory_db, project.host, config.get('p0_pages'))
        if kind in reach.KINDS:
            say(f'\n{kind.capitalize()}: {len(screens)} screens of {project.name}')
            faults, gaps, extra, screens = await reach.run(kind, url, gate, screens, project, config, args, session, say)
        else:
            driver = await start_web_driver(url, gate, headless=not getattr(args, 'watch', False), files_dir=run_dir / 'agent_files',
                                            downloads_path=run_dir / 'agent_files' / 'downloads', storage_state=session if session.exists() else None,
                                            agent=kind)
            say(f'\n{kind.capitalize()}: {len(screens)} screens of {project.name}')
            extra: dict[str, Any] = {}
            try:
                if kind == 'accessibility':
                    keyboard = keyboard_findings(memory_db, project.host)
                    faults, gaps = await audit(driver, screens, lambda d, s: accessibility.look(d, s.page, keyboard.get(s.page)), accessibility.CHECKED, say)  # noqa: B023 - called within this iteration
                elif kind == 'speed':
                    lines = performance.budgets(config.get('budgets'))
                    faults, gaps = await audit(driver, screens, lambda d, s: performance.look(d, s.page, lines), performance.CHECKED, say)  # noqa: B023 - called within this iteration
                elif kind == 'visual':
                    faults, gaps = await audit(driver, screens, visual_look(baselines_of(project), getattr(args, 'build', '') or ''), visual.CHECKED, say)
                else:
                    fields: set[tuple[str, str]] = set()
                    faults, gaps = await audit(driver, screens, lambda d, s: security.look(d, s.page, fields), security.CHECKED, say)  # noqa: B023 - called within this iteration
                    faults = security.site_wide(faults)
            finally:
                await driver.close()
            if kind == 'security':
                if not getattr(args, 'allow_probes', False):
                    gaps.append('active probes (IDOR, reflected input, SQL errors): not run; they need --test-environment and --allow-probes')
                elif not getattr(args, 'test_environment', False):
                    gaps.append('active probes: not run, as only a test environment the client owns may be probed (--test-environment)')
                else:
                    records = sorted({*record_addresses(memory_db, project.host), *(str(a) for a in config.get('record_addresses') or [])})
                    say(f'  Probes: {len(fields)} address fields, {len(records)} record addresses, on {parts.hostname} only')
                    probed, more = await security.probe(url, sorted(fields), records, config.get('security_accounts') or [])
                    faults, gaps = faults + probed, gaps + more
                    screens += [Screen(url, r, 'P1', ['idor']) for r in records] + [Screen(url, 'probes', 'P1', ['reflected-input', 'sql-error'])]
            if kind == 'speed' and getattr(args, 'load', 0):
                if not getattr(args, 'test_environment', False):
                    gaps.append('load: not run, as only a test environment the client owns may be loaded (--test-environment)')
                else:
                    say(f'  Load: {args.load} users for {args.load_seconds}s on {len(screens)} pages, reads only')
                    stats = await performance.load([s.url for s in screens], args.load, args.load_seconds)
                    say(f"  Load: p50 {stats['p50_ms']:.0f} ms, p95 {stats['p95_ms']:.0f} ms, errors {stats['error_rate']:.1%} of {stats['requests']}")
                    faults += performance.judge_load(stats, config.get('load_budget'))
                    screens.append(Screen(url, 'load', 'P1', ['load-p95', 'load-errors']))
                    extra['load'] = stats
        saved = results(kind, project.name, url, screens, faults, getattr(args, 'build', '') or '', {'gaps': gaps, **extra})
        (run_dir / 'results.json').write_text(json.dumps(saved, indent=1), encoding='utf-8')
        for f in faults:
            events.emit('finding', f'{f.title} on {f.page}', severity={'critical': 'high'}.get(f.severity, f.severity), page=f.page, evidence=f.evidence,
                        nextStep=NEXT_STEP[kind].format(f=f))
            say(f'  {f.severity:8} {f.page}: {f.title} ({f.standard})')
        for gap in gaps:
            say(f'  not covered: {gap}')
        say(f'{kind.capitalize()}: {len(faults)} faults on {len(screens)} screens. Results: {run_dir}')
        code = code or (1 if any(f.severity in ('critical', 'high') for f in faults) else 0)
        total[kind] = len(faults)
    events.emit('done', '; '.join(f'{k}: {n} fault{"s" if n != 1 else ""}' for k, n in total.items()), report=str(project.runs_dir))
    return code
