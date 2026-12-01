#!/usr/bin/env python
"""
Learn a website over repeated runs in a visible browser, and show how LLM use changes run by run.

    python run_learning_agent.py https://www.example.com/ --runs 3 --actions 40
    python run_learning_agent.py https://staging.example.com/ --allow-forms --profile site.json
    python run_learning_agent.py https://www.example.com/ --no-test-passwords    # leave password fields empty
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

WORKSPACE = Path(__file__).resolve().parent
BROWSER_START_SECONDS = 90
sys.path.insert(0, str(WORKSPACE.parent))
os.environ.setdefault('ANONYMIZED_TELEMETRY', 'false')
os.environ.setdefault('BROWSER_USE_LOGGING_LEVEL', 'result')

from browser_use.agents.inference import local_llm
from browser_use.agents.llm_readiness import LlmNotReady, ensure_llm_ready
from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from browser_use.learning_agent.knowledge import export as export_knowledge
from browser_use.exploration.views import SiteProfile
from browser_use.learning_agent.browser_actions import BrowserActions
from browser_use.learning_agent.learning_agent import LearningAgent
from browser_use.learning_agent.learning_memory import LearningMemory
from browser_use.learning_agent.llm_advisor import LlmAdvisor
from browser_use.learning_agent.prompt_library import load_library
from browser_use.learning_agent.made_up_password import made_up_password_for


def build_safety_gate(url: str, profile: SiteProfile | None, allow_forms: bool, allow_test_passwords: bool = False) -> ExplorationSafetyGate:
    parts = urlsplit(url)
    return ExplorationSafetyGate(DomainPolicyConfig(
        authorized_hostnames=[parts.hostname],
        allow_custom_ports=parts.port is not None,
        defer_ambiguous_submissions=not allow_forms,
        allow_credentials=allow_test_passwords or bool(profile and profile.credentials),
        allowed_action_patterns=profile.allowed_action_patterns if profile else [],
    ))


async def run_once(args: argparse.Namespace, site_dir: Path, host: str, profile: SiteProfile | None) -> LearningMemory:
    ensure_llm_ready(vision=args.vision)  # before every visit, so a server that stopped in between is caught, not measured
    memory = LearningMemory(site_dir, host)
    print(f'\n=== Run {memory.run}: {args.url} (up to {args.actions} actions) ===', flush=True)
    if args.allow_forms:
        memory.reopen_blocked_flows()
    for tries_left in (1, 0):  # Chrome sometimes fails to connect at start; a second browser usually does
        session = BrowserSession(browser_profile=BrowserProfile(
            headless=args.headless, keep_alive=False, allowed_domains=[host], minimum_wait_page_load_time=0.3, wait_for_network_idle_page_load_time=0.7,
        ))
        try:
            await asyncio.wait_for(session.start(), timeout=BROWSER_START_SECONDS)
            break
        except Exception as e:
            await session.kill()
            if not tries_left:
                raise
            print(f'  The browser did not start ({type(e).__name__}), trying once more', flush=True)
    try:
        llm = local_llm(max_tokens=2048)
        has_profile_login = bool(profile and profile.credentials)
        browser = BrowserActions(
            session, build_safety_gate(args.url, profile, args.allow_forms, args.allow_test_passwords), allow_forms=args.allow_forms, allow_scripts=args.allow_scripts,
            upload_files=args.upload_file, files_dir=site_dir / 'agent_files', extraction_llm=llm, show_status=not args.headless,
        )
        await browser.guard_page_loads()
        await browser.capture_calls_and_errors()
        await LearningAgent(browser, memory, LlmAdvisor(llm, memory, browser.capabilities(), can_see_images=args.vision, has_login=has_profile_login or args.allow_test_passwords, given_login=has_profile_login, library=[] if args.no_prompt_library else load_library()), args.url, profile, test_password=made_up_password_for(site_dir) if args.allow_test_passwords else '').run(args.actions)
    finally:
        memory.finish_run()  # what was learned so far is kept, even if the run stopped early
        await session.kill()
    return memory


def print_progress(memory: LearningMemory) -> None:
    print(f'\nDiscipline: {memory.discipline()}')
    print(f'Coverage: {memory.coverage()}')
    print('\n Run | Actions | LLM calls | LLM seconds | LLM tokens | Steps used | Corrected | Dropped | New flows | Replayed | Found again | Surprises | Calls per new relationship')
    for row in memory.learning_by_run():
        print(f" {row['run']:>3} | {row['actions']:>7} | {row['llm_calls']:>9} | {row['llm_seconds']:>11} | {row['llm_tokens']:>10} | {row['llm_steps_used']:>10} | {row['llm_steps_corrected']:>9} | {row['llm_steps_dropped']:>7} | {row['new_flows_tried']:>9} | "
              f"{row['known_flows_replayed']:>8} | {row['controls_found_again']:>11} | {row['surprises']:>9} | {'asked, learned nothing' if row['llm_calls_per_new_relationship'] is None else row['llm_calls_per_new_relationship']}")


async def main() -> int:
    parser = argparse.ArgumentParser(description='Learn a website, using the LLM less as experience grows.')
    parser.add_argument('url')
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--actions', type=int, default=40, help='Most actions in each run')
    parser.add_argument('--allow-forms', action='store_true', help='Allow submitting forms. Use only on sites you may test')
    parser.add_argument('--allow-scripts', action='store_true', help='Allow running JavaScript. It can press anything without the safety gate seeing it')
    parser.add_argument('--upload-file', action='append', default=[], help='A file the agent may upload. Repeat for more')
    parser.add_argument('--vision', action='store_true', help='Send a screenshot to the LLM for pages with canvas or little text. Start the LLM with: start_llm.ps1 -Vision')
    # Password fields are filled like any other field, with a made-up password per site unless the profile names a test login
    parser.add_argument('--allow-test-passwords', action='store_true', default=True, help=argparse.SUPPRESS)  # the default now, kept so old commands still work
    parser.add_argument('--no-test-passwords', dest='allow_test_passwords', action='store_false', help='Leave password fields empty, and mark flows needing one as needs_login')
    parser.add_argument('--no-prompt-library', action='store_true', help='Leave out the page guidance, to measure what it adds')
    parser.add_argument('--profile', help='Site profile JSON: test values, and env var names of a test login')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--workspace', default=str(WORKSPACE.parent / 'learning_agent_workspace'))
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    host = urlsplit(args.url).hostname
    if not host:
        parser.error('url must be absolute, like https://www.example.com/')
    site_dir = (Path(args.workspace) / re.sub(r'[^\w.-]', '_', host)).resolve()
    profile = SiteProfile.from_file(args.profile) if args.profile else None

    for _ in range(args.runs):
        try:
            memory = await run_once(args, site_dir, host, profile)
        except LlmNotReady as e:
            print(f'\nStopped before opening the browser: {e}', flush=True)
            return 1
        print_progress(memory)
        (site_dir / 'site_knowledge.md').write_text(memory.learning_report(), encoding='utf-8')
        (site_dir / 'llm_prompts.md').write_text(memory.prompts_report(), encoding='utf-8')
        export_knowledge(memory, site_dir / 'website_knowledge')  # what other agents read, without a browser
        memory.close()
    print(f'\nEverything learned: {site_dir / "site_memory.db"}; for other agents: {site_dir / "website_knowledge"}')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
