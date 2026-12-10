"""`qa audit NAME`: the specialists asked for, each on the screens the learner knows, saved as a run the gate reads."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from qa_agents import events
from qa_agents.specialists import accessibility
from qa_agents.specialists.base import results
from qa_agents.specialists.runner import audit, known_screens

SPECIALISTS = ('accessibility',)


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


async def run_audit(project: Any, args: argparse.Namespace, say=print) -> int:
    from qa_agents.drivers.web import start_web_driver
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
    from qa_agents.learning_agent.run import session_file

    config = project.load()
    url = config['url']
    memory_db = project.dir / 'site_memory.db'
    if not memory_db.exists():
        say(f'Nothing is learned about {project.name} yet: the specialists look at the screens it knows. Run: qa learn {project.name}')
        return 2
    asked = [k.strip() for k in (args.only or ','.join(SPECIALISTS)).split(',') if k.strip()]
    unknown = [k for k in asked if k not in SPECIALISTS]
    if unknown:
        say(f"No specialist {', '.join(unknown)}. There are: {', '.join(SPECIALISTS)}")
        return 2
    parts = urlsplit(url)
    gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=[parts.hostname], allow_custom_ports=parts.port is not None, allow_credentials=True))
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    session = session_file(project.dir)
    code = 0
    for kind in asked:
        run_dir = project.runs_dir / f'{stamp}-{kind}'
        run_dir.mkdir(parents=True, exist_ok=True)
        screens = known_screens(memory_db, project.host, config.get('p0_pages'))
        driver = await start_web_driver(url, gate, headless=not getattr(args, 'watch', False), files_dir=run_dir / 'agent_files',
                                        downloads_path=run_dir / 'agent_files' / 'downloads', storage_state=session if session.exists() else None)
        say(f'\n{kind.capitalize()}: {len(screens)} screens of {project.name}')
        try:
            keyboard = keyboard_findings(memory_db, project.host)
            faults, gaps = await audit(driver, screens, lambda d, s: accessibility.look(d, s.page, keyboard.get(s.page)), accessibility.CHECKED, say)
        finally:
            await driver.close()
        saved = results(kind, project.name, url, screens, faults, getattr(args, 'build', '') or '', {'gaps': gaps})
        (run_dir / 'results.json').write_text(json.dumps(saved, indent=1), encoding='utf-8')
        for f in faults:
            events.emit('finding', f'{f.title} on {f.page}', severity={'critical': 'high'}.get(f.severity, f.severity), page=f.page, evidence=f.evidence,
                        nextStep=f'Check {f.standard} on {f.page} by hand, with a screen reader or the keyboard')
            say(f'  {f.severity:8} {f.page}: {f.title} ({f.standard})')
        for gap in gaps:
            say(f'  not covered: {gap}')
        say(f'{kind.capitalize()}: {len(faults)} faults on {len(screens)} screens. Results: {run_dir}')
        code = code or (1 if any(f.severity in ('critical', 'high') for f in faults) else 0)
    return code
