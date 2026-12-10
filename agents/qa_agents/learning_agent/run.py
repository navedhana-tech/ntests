#!/usr/bin/env python
"""
Learn a website over repeated runs in a visible browser, and show how LLM use changes run by run.

    python -m qa_agents.learning_agent.run https://www.example.com/ --runs 3 --actions 40
    python -m qa_agents.learning_agent.run https://staging.example.com/ --allow-forms --profile site.json
    python -m qa_agents.learning_agent.run https://www.example.com/ --no-test-passwords    # leave password fields empty
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

BROWSER_START_SECONDS = 90
SESSION_FILE = 'browser_session.json'


def session_file(site_dir: Path) -> Path:
    """The browser's cookies and storage, kept in the project folder between runs by browser-use's storage state watchdog: loaded
    when the browser starts, saved whenever cookies change. A login then carries over, and each test case skips signing in again.
    It holds live session cookies, so it stays with the project and is never exported."""
    return Path(site_dir) / SESSION_FILE


REPAIRS_FILE = 'repairs.json'


def read_repairs(site_dir: Path) -> set[str]:
    """The flows `qa repair-tests` asks to replay first, as their exported tests could no longer find a control."""
    try:
        return {str(r['flow']) for r in json.loads((Path(site_dir) / REPAIRS_FILE).read_text(encoding='utf-8')) if isinstance(r, dict) and r.get('flow')}
    except (OSError, ValueError, TypeError):
        return set()


os.environ.setdefault('ANONYMIZED_TELEMETRY', 'false')
os.environ.setdefault('BROWSER_USE_LOGGING_LEVEL', 'result')

from qa_agents.drivers.web import start_web_driver
from qa_agents.events import say
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.exploration.views import SiteProfile
from qa_agents.learning_agent.approvals import Approvals
from qa_agents.learning_agent.knowledge import export as export_knowledge
from qa_agents.learning_agent.learning_agent import LearningAgent
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.llm_advisor import LlmAdvisor
from qa_agents.learning_agent.made_up_password import made_up_password_for
from qa_agents.learning_agent.prompt_library import load_library
from qa_agents.llm.inference import local_llm
from qa_agents.llm.llm_readiness import LlmNotReady, ensure_llm_ready
from qa_agents.llm.vision import vision_from_env
from qa_agents.paths import DATA_HOME


def build_safety_gate(url: str, profile: SiteProfile | None, allow_forms: bool, allow_test_passwords: bool = False) -> ExplorationSafetyGate:
    parts = urlsplit(url)
    return ExplorationSafetyGate(DomainPolicyConfig(
        authorized_hostnames=[parts.hostname or ''],
        allow_custom_ports=parts.port is not None,
        defer_ambiguous_submissions=not allow_forms,
        allow_credentials=allow_test_passwords or bool(profile and profile.credentials),
        allowed_action_patterns=profile.allowed_action_patterns if profile else [],
    ))


async def run_once(args: argparse.Namespace, site_dir: Path, host: str, profile: SiteProfile | None) -> LearningMemory:
    ensure_llm_ready(vision=args.vision)  # before every visit, so a server that stopped in between is caught, not measured
    memory = LearningMemory(site_dir, host)
    say('visit', f'\n=== Run {memory.run}: {args.url} (up to {args.actions} actions) ===', text=f'Visit {memory.run} to {args.url}', number=memory.run)
    if corrected := memory.corrections.read_file(site_dir):
        say('note', f'  {corrected} finding(s) triaged by a person since the last visit, taken into what is known')
    memory.repair_first = read_repairs(site_dir)
    if memory.repair_first:
        say('note', f'  Replaying first {len(memory.repair_first)} flow(s) whose exported tests broke')
    if args.allow_forms:
        memory.reopen_blocked_flows()
    llm = local_llm(max_tokens=2048)
    has_profile_login = bool(profile and profile.credentials)
    for tries_left in (1, 0):  # Chrome sometimes fails to connect at start; a second browser usually does
        try:
            browser = await asyncio.wait_for(start_web_driver(
                args.url, build_safety_gate(args.url, profile, args.allow_forms, args.allow_test_passwords), headless=args.headless,
                files_dir=site_dir / 'agent_files', downloads_path=Path(site_dir) / 'agent_files' / 'downloads',  # what a download button gives, kept with the project
                storage_state=session_file(site_dir) if getattr(args, 'keep_session', False) else None, allow_forms=args.allow_forms,
                allow_scripts=args.allow_scripts, upload_files=args.upload_file, extraction_llm=llm,
                approvals=Approvals(site_dir, wait_seconds=args.ask_before_risky) if getattr(args, 'ask_before_risky', 0) else None,
                keyboard_only=getattr(args, 'keyboard_only', False), pace=getattr(args, 'pace', None),
                vision=vision_from_env(),
            ), timeout=BROWSER_START_SECONDS)
            break
        except Exception as e:
            if not tries_left:
                raise
            say('note', f'  The browser did not start ({type(e).__name__}), trying once more')
    try:
        agent = LearningAgent(
            browser,
            memory,
            LlmAdvisor(
                llm,
                memory,
                browser.capabilities().actions,
                can_see_images=args.vision,
                has_login=has_profile_login or args.allow_test_passwords,
                given_login=has_profile_login,
                library=[] if args.no_prompt_library else load_library(),
            ),
            args.url,
            profile,
            test_password=made_up_password_for(site_dir) if args.allow_test_passwords else '',
        )
        agent.screens_dir = Path(site_dir) / 'screens'
        await agent.run(args.actions)
    finally:
        memory.finish_run()  # what was learned so far is kept, even if the run stopped early
        await browser.close()
    return memory


def print_progress(memory: LearningMemory) -> None:
    say('summary', f'\nDiscipline: {memory.discipline()}')
    say('summary', f'Coverage: {memory.coverage()}')
    say(
        'summary',
        '\n Run | Actions | LLM calls | LLM seconds | LLM tokens | Steps used | Corrected | Dropped | New flows | Replayed | Found again | Surprises | Calls per new relationship',
    )
    for row in memory.learning_by_run():
        say(
            'summary',
            f" {row['run']:>3} | {row['actions']:>7} | {row['llm_calls']:>9} | {row['llm_seconds']:>11} | {row['llm_tokens']:>10} | {row['llm_steps_used']:>10} | "
            f"{row['llm_steps_corrected']:>9} | {row['llm_steps_dropped']:>7} | {row['new_flows_tried']:>9} | "
            f"{row['known_flows_replayed']:>8} | {row['controls_found_again']:>11} | {row['surprises']:>9} | "
            f"{'asked, learned nothing' if row['llm_calls_per_new_relationship'] is None else row['llm_calls_per_new_relationship']}",
        )


async def main() -> int:
    parser = argparse.ArgumentParser(description='Learn a website, using the LLM less as experience grows.')
    parser.add_argument('url')
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--actions', type=int, default=40, help='Most actions in each run')
    parser.add_argument('--allow-forms', action='store_true', help='Allow submitting forms. Use only on sites you may test')
    parser.add_argument(
        '--allow-scripts', action='store_true', help='Allow running JavaScript. It can press anything without the safety gate seeing it'
    )
    parser.add_argument(
        '--ask-before-risky',
        type=int,
        default=0,
        metavar='SECONDS',
        help='Ask a person before deleting, paying, publishing or changing security settings, waiting this long; no answer is a no',
    )
    parser.add_argument('--upload-file', action='append', default=[], help='A file the agent may upload. Repeat for more')
    parser.add_argument(
        '--pace', choices=['fast', 'human'], help="The agent's pointer and typing speed: fast (default headless) or human (default when watched)"
    )
    parser.add_argument(
        '--keyboard-only',
        action='store_true',
        help='Reach and use every control with Tab, Enter, Space and arrows only; what the keyboard cannot reach or use is an accessibility finding',
    )
    parser.add_argument(
        '--vision',
        action='store_true',
        help='Send a screenshot to the LLM for pages with canvas or little text. Start the LLM with: start_llm.ps1 -Vision',
    )
    # Password fields are filled like any other field, with a made-up password per site unless the profile names a test login
    parser.add_argument(
        '--allow-test-passwords', action='store_true', default=True, help=argparse.SUPPRESS
    )  # the default now, kept so old commands still work
    parser.add_argument(
        '--no-test-passwords',
        dest='allow_test_passwords',
        action='store_false',
        help='Leave password fields empty, and mark flows needing one as needs_login',
    )
    parser.add_argument('--no-prompt-library', action='store_true', help='Leave out the page guidance, to measure what it adds')
    parser.add_argument('--profile', help='Site profile JSON: test values, and env var names of a test login')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--workspace', default=str(DATA_HOME / 'learning'))
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')  # type: ignore[union-attr]

    host = urlsplit(args.url).hostname
    if not host:
        parser.error('url must be absolute, like https://www.example.com/')
    site_dir = (Path(args.workspace) / re.sub(r'[^\w.-]', '_', host)).resolve()
    profile = SiteProfile.from_file(args.profile) if args.profile else None

    for _ in range(args.runs):
        try:
            memory = await run_once(args, site_dir, host, profile)
        except LlmNotReady as e:
            say('fatal', f'\nStopped before opening the browser: {e}', text=str(e))
            return 1
        print_progress(memory)
        (site_dir / 'site_knowledge.md').write_text(memory.learning_report(), encoding='utf-8')
        (site_dir / 'llm_prompts.md').write_text(memory.prompts_report(), encoding='utf-8')
        export_knowledge(memory, site_dir / 'website_knowledge')  # what other agents read, without a browser
        memory.close()
    say(
        'done',
        f'\nEverything learned: {site_dir / "site_memory.db"}; for other agents: {site_dir / "website_knowledge"}',
        text=f'Everything learned: {site_dir / "site_memory.db"}; for other agents: {site_dir / "website_knowledge"}',
    )
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
