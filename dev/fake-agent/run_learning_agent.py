#!/usr/bin/env python
"""
A stand-in for the agents' run_learning_agent.py, for developing and testing ntests without a browser or a model.
It takes the same arguments, prints a recorded real run line by line with pauses like the real thing, and leaves a
small site_memory.db in --workspace with what the run showed: pages, flows and each visit's verdicts.

    Settings > Agents folder: <this folder>
    NTESTS_FAKE_DELAY=0.05      faster
    NTESTS_FAKE_FAIL=1          stops the way a missing model does
    NTESTS_FAKE_BREAK=Register  flows whose goal contains this fail from the second visit on: a regression
    NTESTS_FAKE_JSON=1          also prints events and findings as JSON lines, as in docs/AGENT_PROTOCOL.md
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

parser = argparse.ArgumentParser()
parser.add_argument('url')
parser.add_argument('--runs', type=int, default=3)
parser.add_argument('--actions', type=int, default=40)
parser.add_argument('--workspace', default='.')
for flag in ('--allow-forms', '--headless', '--vision', '--allow-scripts', '--no-test-passwords'):
    parser.add_argument(flag, action='store_true')
parser.add_argument('--profile')
args = parser.parse_args()

delay = float(os.environ.get('NTESTS_FAKE_DELAY', '0.4'))
breaking = os.environ.get('NTESTS_FAKE_BREAK', '').lower()
if os.environ.get('NTESTS_FAKE_FAIL'):
    print(f'\nStopped before opening the browser: The local model at {os.environ.get("LOCAL_LLM_BASE_URL")} does not answer.', flush=True)
    sys.exit(1)

host = urlsplit(args.url).hostname
site_dir = Path(args.workspace) / re.sub(r'[^\w.-]', '_', host)
site_dir.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(site_dir / 'site_memory.db')
db.executescript("""
CREATE TABLE IF NOT EXISTS runs (website TEXT, run INTEGER, started TEXT, ended TEXT, actions INTEGER DEFAULT 0, new_nodes INTEGER DEFAULT 0, new_edges INTEGER DEFAULT 0, surprises INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS page_meanings (website TEXT, page TEXT, purpose TEXT, run INTEGER, support INTEGER DEFAULT 0, doubts INTEGER DEFAULT 0, PRIMARY KEY (website, page));
CREATE TABLE IF NOT EXISTS learned_flows (website TEXT, id TEXT, page TEXT, url TEXT, goal TEXT, importance INTEGER, steps TEXT, source TEXT, status TEXT, failures INTEGER DEFAULT 0, times_done INTEGER DEFAULT 0, last_run INTEGER DEFAULT 0, last_result TEXT DEFAULT '', expect TEXT DEFAULT '', verdict TEXT DEFAULT '', intent TEXT DEFAULT 'normal', outcome TEXT DEFAULT '', PRIMARY KEY (website, id));
CREATE TABLE IF NOT EXISTS observations (website TEXT, id INTEGER PRIMARY KEY AUTOINCREMENT, run INTEGER, flow TEXT, goal TEXT, intent TEXT, page TEXT, controls TEXT, typed TEXT, facts_before TEXT, facts_after TEXT, went_to TEXT, reply TEXT, tone TEXT, calls TEXT, verdict TEXT, previous INTEGER, explanation TEXT DEFAULT '', belief TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS site_overview (website TEXT PRIMARY KEY, run INTEGER, purpose TEXT, journeys TEXT, questions TEXT, evidence TEXT, rules TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS llm_usage (website TEXT, run INTEGER, purpose TEXT, seconds REAL, succeeded INTEGER, prompt_tokens INTEGER DEFAULT 0, answer_tokens INTEGER DEFAULT 0);
""")
first_visit = (db.execute('SELECT MAX(run) FROM runs WHERE website = ?', (host,)).fetchone()[0] or 0) + 1


def remember(visit, flow):
    """One flow run, as the agents keep it: the flow's latest state, and an observation of this run."""
    flow_id = hashlib.sha256(flow['goal'].encode()).hexdigest()[:16]
    intent = 'negative' if re.search(r'invalid|empty|wrong|without|error', flow['goal'], re.I) else 'normal'
    verdict = flow.get('verdict', '')
    if breaking and breaking in flow['goal'].lower() and visit > first_visit:
        verdict, flow['result'] = 'did_not_work', 'nothing visible: the button did nothing'
    db.execute(
        'INSERT INTO learned_flows (website, id, page, url, goal, importance, steps, source, status, times_done, last_run, last_result, verdict, intent) '
        "VALUES (?, ?, ?, ?, ?, ?, '[]', 'llm', 'done', 1, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET times_done = times_done + 1, last_run = excluded.last_run, "
        'last_result = excluded.last_result, verdict = excluded.verdict',
        (host, flow_id, flow['page'], args.url, flow['goal'], flow['importance'], visit, flow.get('result', ''), verdict, intent),
    )
    db.execute(
        "INSERT INTO observations (website, run, flow, goal, intent, page, controls, typed, facts_before, facts_after, went_to, reply, tone, calls, verdict, explanation, belief) "
        "VALUES (?, ?, ?, ?, ?, ?, '[]', '{}', '[]', '[]', ?, '[]', '', '[]', ?, ?, ?)",
        (host, visit, flow_id, flow['goal'], intent, flow['page'], flow['page'], verdict, flow.get('understood', ''), flow.get('rule', '')),
    )
    return verdict


lines = (Path(__file__).parent / 'recorded_run.txt').read_text(encoding='utf-8').splitlines()
visit, visits_done, page, flow, started = first_visit - 1, 0, '/', None, ''
for line in lines:
    text = line.strip()
    if text.startswith('=== Run '):
        if flow:
            remember(visit, flow)
            flow = None
        if visits_done:
            db.execute("UPDATE runs SET ended = ? WHERE website = ? AND run = ?", (datetime.now().isoformat(), host, visit))
        visits_done += 1
        if visits_done > args.runs:
            break
        visit += 1
        db.execute('INSERT INTO runs (website, run, started, actions) VALUES (?, ?, ?, ?)', (host, visit, datetime.now().isoformat(), args.actions))
        db.commit()  # so ntests can read each visit while the next runs
        line = f'=== Run {visit}: {args.url} (up to {args.actions} actions) ==='
    elif m := re.match(r'LLM on (\S+?): (.*)', text):
        page = m.group(1)
        db.execute('INSERT OR REPLACE INTO page_meanings (website, page, purpose, run) VALUES (?, ?, ?, ?)', (host, page, m.group(2), visit))
        db.execute("INSERT INTO llm_usage VALUES (?, ?, 'understand_page', 20.0, 1, 2000, 300)", (host, visit))
    elif m := re.match(r'(Trying|Checking) \[(\d+)\] (.+)', text):
        if flow:
            remember(visit, flow)
        flow = {'goal': m.group(3), 'importance': int(m.group(2)), 'page': page}
    elif flow and text.startswith('Understood: '):
        meaning, _, rule = text.removeprefix('Understood: ').partition(' | rule: ')
        flow['understood'], flow['rule'] = meaning, rule
        db.execute("INSERT INTO llm_usage VALUES (?, ?, 'explain_observation', 8.0, 1, 1500, 150)", (host, visit))
    elif flow and (m := re.match(r'(.*?)\s*\[(worked|did_not_work|unclear)\]$', text)) and line.startswith('    '):
        flow['result'], flow['verdict'] = m.group(1), m.group(2)
        if breaking and breaking in flow['goal'].lower() and visit > first_visit:
            line = '    nothing visible: the button did nothing [did_not_work]'
    elif text.startswith('Site overview: '):
        db.execute("INSERT OR REPLACE INTO site_overview (website, run, purpose, journeys, questions, rules) VALUES (?, ?, ?, '[]', '[]', '[]')",
                   (host, visit, text.removeprefix('Site overview: ')))
    print(line, flush=True)
    time.sleep(delay * (3 if text.startswith(('LLM on', 'Understood')) else 1))
if flow:
    remember(visit, flow)
db.execute("UPDATE runs SET ended = ? WHERE website = ? AND run = ? AND ended IS NULL", (datetime.now().isoformat(), host, visit))
db.commit()
if os.environ.get('NTESTS_FAKE_JSON'):
    for event in (
        {'type': 'note', 'text': 'Checking images and labels on every page read'},
        {'type': 'finding', 'severity': 'low', 'text': 'Images without alt text', 'page': '/', 'number': visit,
         'evidence': '3 of 12 product images have no alt text', 'nextStep': 'Open the page with a screen reader and listen to the product list.'},
        {'type': 'finding', 'severity': 'high', 'text': 'Checkout button has no accessible name', 'page': '/checkout', 'number': visit,
         'evidence': '<button class="btn-primary"><svg/></button>', 'nextStep': 'Tab to the button with a screen reader on.'},
    ):
        print(json.dumps(event), flush=True)
        time.sleep(delay)
print(f'\nEverything learned: {site_dir / "site_memory.db"} and {site_dir / "site_knowledge.md"}', flush=True)
