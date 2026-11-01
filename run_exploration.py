#!/usr/bin/env python
"""
Production Entry Point for Persistent Website Exploration Agent.

Usage examples:
    python run_exploration.py
    python run_exploration.py "Explore https://www.saucedemo.com/ and inspect product details"
    python run_exploration.py --url https://www.saucedemo.com/ --max-steps 10 --headless
    python run_exploration.py --task "Test login flow" --url https://www.saucedemo.com/ --no-replay
"""
import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Fix Windows console UTF-8 output encoding for emojis and non-ascii text
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# Ensure parent directory is on sys.path so 'browser_use' is importable
workspace_dir = Path(__file__).parent.resolve()
parent_dir = workspace_dir.parent.resolve()
if str(parent_dir) not in sys.path:
    sys.path.insert(0, str(parent_dir))
if str(workspace_dir) not in sys.path:
    sys.path.insert(0, str(workspace_dir))

from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.exploration import ExplorationConfig, PersistentExplorationAgent
from browser_use.exploration.views import SiteProfile
from browser_use.knowledge import ObservationDataset, WebsiteKnowledgeStore
from browser_use.knowledge.report import export_markdown_report_file
from browser_use.llm.openai.chat import ChatOpenAI


def clean_stale_browser_locks(user_data_dir: Path) -> None:
    """Removes dangling Chrome lockfiles that cause startup deadlocks."""
    if not user_data_dir.exists():
        return
    for pattern in ("Singleton*", "*lock*"):
        for item in user_data_dir.glob(pattern):
            try:
                if item.is_file() or item.is_symlink():
                    item.unlink(missing_ok=True)
                elif item.is_dir() and item.name.startswith("Singleton"):
                    import shutil
                    shutil.rmtree(item, ignore_errors=True)
            except Exception:
                pass


# ==========================================
# 1. Project-Local Storage Configuration
# ==========================================
DATA_DIR = Path(os.getenv('BROWSER_USE_DATA_DIR', str(workspace_dir.parent / 'browser_use_data'))).resolve()
BROWSER_STORAGE_DIR = DATA_DIR / 'browser'
USER_DATA_DIR = BROWSER_STORAGE_DIR / 'user_data'
DOWNLOADS_DIR = BROWSER_STORAGE_DIR / 'downloads'
RECORDINGS_DIR = BROWSER_STORAGE_DIR / 'recordings'
TRACES_DIR = BROWSER_STORAGE_DIR / 'traces'
KNOWLEDGE_STORAGE_DIR = DATA_DIR / 'knowledge'
DATASETS_EXPORT_DIR = KNOWLEDGE_STORAGE_DIR / 'datasets'

for d in (USER_DATA_DIR, DOWNLOADS_DIR, RECORDINGS_DIR, TRACES_DIR, KNOWLEDGE_STORAGE_DIR, DATASETS_EXPORT_DIR):
    d.mkdir(parents=True, exist_ok=True)

# ==========================================
# 2. Local LLM Configuration (llama-server)
# ==========================================
LOCAL_LLM_BASE_URL = os.getenv('LOCAL_LLM_BASE_URL', 'http://127.0.0.1:8080/v1')
LOCAL_LLM_MODEL = os.getenv('LOCAL_LLM_MODEL', 'Qwen3.5-4B-Q4_K_M.gguf')
LOCAL_LLM_API_KEY = os.getenv('LOCAL_LLM_API_KEY', 'not-needed')

DEFAULT_TASK = "Go to https://www.saucedemo.com/ explore this website and collect state evidence"


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Persistent Exploration Agent on any authorized website."
    )
    parser.add_argument(
        'task',
        nargs='?',
        default=DEFAULT_TASK,
        help="Exploration task or URL to explore (default: SauceDemo)",
    )
    parser.add_argument(
        '--url',
        type=str,
        default='https://www.saucedemo.com/',
        help="Explicit starting URL (default: https://www.saucedemo.com/)",
    )
    parser.add_argument(
        '--section',
        type=str,
        default=None,
        help="Specific website section or flow to explore (e.g. 'Wall Tiles', 'Floor Tiles', 'Kitchen', 'Bathroom', 'Cart')",
    )
    parser.add_argument(
        '--mode',
        type=str,
        choices=['hybrid', 'llm', 'fast'],
        default=None,
        help="Exploration mode: 'hybrid' (smart candidate ranking + LLM arbitration), 'llm' (pure LLM reasoning via Agent), 'fast' (high-speed smart heuristics)",
    )
    parser.add_argument(
        '--max-steps',
        type=int,
        default=25,
        help="Maximum exploration steps (default: 25)",
    )
    parser.add_argument(
        '--max-states',
        type=int,
        default=30,
        help="Maximum unique page states to discover (default: 30)",
    )
    parser.add_argument(
        '--headless',
        action='store_true',
        default=False,
        help="Run browser in headless background mode (default: False/headed)",
    )
    parser.add_argument(
        '--no-replay',
        action='store_true',
        default=False,
        help="Disable automatic workflow replay of previously discovered paths",
    )
    parser.add_argument(
        '--no-vector',
        action='store_true',
        default=False,
        help="Disable vector semantic retrieval (operates deterministically with lexical BM25 fallback)",
    )
    parser.add_argument(
        '--export',
        type=str,
        default=None,
        help="Custom export path for observation dataset JSON (default: data/knowledge/datasets/)",
    )
    parser.add_argument(
        '--force-llm',
        action='store_true',
        default=False,
        help="Force LLM to evaluate and select actions at every exploration step instead of using deterministic heuristics",
    )
    parser.add_argument(
        '--no-planner',
        action='store_true',
        default=False,
        help="Disable the hybrid candidate planner completely and let the LLM drive exploration directly",
    )
    parser.add_argument(
        '--vision',
        type=str,
        choices=['off', 'adaptive', 'always'],
        default='off',
        help="Vision screenshot mode: 'off' (default: pure text DOM for fast and reliable exploration), 'adaptive' (text-first, screenshots only on stubborn loops/failures), 'always' (screenshots on every step)",
    )
    parser.add_argument(
        '--fast',
        action='store_true',
        default=False,
        help="Fast mode: spontaneous deterministic exploration with smart anti-trap heuristics",
    )
    parser.add_argument(
        '--clean-session',
        action='store_true',
        default=False,
        help="Wipe browser session user data directory before launching to guarantee clean state",
    )
    parser.add_argument(
        '--no-precommit',
        action='store_true',
        default=False,
        help="Disable CDP pre-commit navigation interception for maximum raw browsing speed",
    )
    parser.add_argument(
        '--report',
        type=str,
        default=None,
        help="Custom export path for generated markdown report (default: alongside dataset JSON)",
    )
    parser.add_argument(
        '--profile',
        type=str,
        default=None,
        help="JSON site profile: environment, field_values, credentials (env var names), allowed_action_patterns",
    )
    parser.add_argument(
        '--storage-state',
        type=str,
        default=None,
        help="JSON file to load cookies and storage from and save them to, so a login survives between runs. Contains secrets: keep it private",
    )
    parser.add_argument(
        '--record-har',
        action='store_true',
        default=False,
        help="Save a network log (HTTPS only, no response bodies) next to the dataset. Contains URLs and headers: keep it private",
    )
    parser.add_argument(
        '--allow-forms',
        action='store_true',
        default=False,
        help="Allow autonomous form filling (dummy credentials for test logins) and submission button exploration",
    )
    return parser.parse_args()


async def main() -> int:
    args = parse_arguments()
    import re
    from urllib.parse import urlparse

    # Mode resolution
    if args.mode:
        mode = args.mode
    elif args.no_planner:
        mode = 'llm'
    elif args.fast:
        mode = 'fast'
    else:
        mode = 'hybrid'

    # Intelligent Task Formulation:
    raw_url = args.url or 'https://www.saucedemo.com/'
    if args.task != DEFAULT_TASK:
        task = args.task
        url_match = re.search(r'https?://[^\s<>"\']+', task)
        if url_match:
            raw_url = url_match.group(0)
        elif args.url and args.url not in task:
            task = f"Go to {args.url} and {task}"
        if args.section and args.section.lower() not in task.lower():
            task = f"{task} focusing on the '{args.section}' section"
    else:
        if args.url and args.url != 'https://www.saucedemo.com/':
            raw_url = args.url
            if args.section:
                task = f"Go to {args.url} and systematically explore the '{args.section}' section, including categories, products, filters, and user flows to collect state evidence."
            else:
                task = f"Go to {args.url} and systematically explore website navigation, product catalog, categories, and key user flows to collect state evidence."
        elif args.section:
            task = f"Go to https://www.saucedemo.com/ and explore the '{args.section}' flow and collect state evidence."
        else:
            task = DEFAULT_TASK

    # Extract target hostname for strict safety gate & pre-commit interception
    parsed_start = urlparse(raw_url)
    start_domain = parsed_start.netloc.split(':')[0] if parsed_start.netloc else 'www.saucedemo.com'

    # Fast Mode resolution
    is_fast_mode = (mode == 'fast')
    is_llm_mode = (mode == 'llm')
    effective_vision = 'off' if (is_fast_mode and args.vision == 'adaptive') else args.vision
    enable_vector = not args.no_vector
    enable_precommit = not args.no_precommit

    # Clean stale locks or wipe user profile
    if args.clean_session:
        print(">> Cleaning browser profile session storage...")
        import shutil
        shutil.rmtree(USER_DATA_DIR, ignore_errors=True)
        USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    else:
        clean_stale_browser_locks(USER_DATA_DIR)

    print("=" * 65)
    print("  🌐 Persistent Website Exploration Agent")
    print("=" * 65)
    print(f">> Task: {task}")
    print(f">> Target Hostname: {start_domain}")
    if args.section:
        print(f">> Target Section: {args.section}")
    print(f">> Exploration Strategy: {mode.upper()} mode")
    print(f">> Pre-Commit Interception: {'Enabled (Document-only)' if enable_precommit else 'Disabled'}")
    print(f">> Local LLM Endpoint: {LOCAL_LLM_BASE_URL} ({LOCAL_LLM_MODEL})")
    print(f">> Knowledge Storage: {KNOWLEDGE_STORAGE_DIR}")
    print(f">> Headless Mode: {args.headless}")
    print(f">> Max Steps: {args.max_steps} | Max States: {args.max_states}")
    print(f">> Workflow Replay Enabled: {not args.no_replay}")
    print(f">> Vector Retrieval: {'Enabled' if enable_vector else 'Disabled (Deterministic Lexical Fallback)'}")
    if is_llm_mode:
        planner_desc = "Pure LLM Agent (Cognitive action selection on every step)"
    elif args.force_llm:
        planner_desc = "Hybrid Planner + Force LLM Candidate Selection every step"
    elif is_fast_mode:
        planner_desc = "Fast Mode (Anti-trap heuristics + instant step execution)"
    else:
        planner_desc = "Hybrid Planner (Anti-trap heuristics + LLM ambiguity arbitration)"
    print(f">> Decision Mode: {planner_desc}")
    vision_desc = {
        'adaptive': 'Adaptive (Fast text-only; screenshots on loops, failures & complex modals)',
        'always': 'Always (Screenshots sent on every step)',
        'off': 'Off (Pure text prompts only, fastest)',
    }.get(effective_vision, effective_vision)
    print(f">> Vision Policy: {vision_desc}\n")

    # 1. Initialize LLM
    llm = ChatOpenAI(
        model=LOCAL_LLM_MODEL,
        base_url=LOCAL_LLM_BASE_URL,
        api_key=LOCAL_LLM_API_KEY,
        temperature=0.1,
        max_completion_tokens=2048,
        extra_body={'chat_template_kwargs': {'enable_thinking': False}},  # otherwise thinking uses up the token budget
    )

    # 2. Browser Profile & Session
    browser_profile = BrowserProfile(
        headless=args.headless,
        keep_alive=False,
        user_data_dir=USER_DATA_DIR,
        downloads_path=DOWNLOADS_DIR,
        record_video_dir=None,
        traces_dir=TRACES_DIR,
        storage_state=args.storage_state,
        record_har_path=(
            KNOWLEDGE_STORAGE_DIR / 'har' / f"run_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.har" if args.record_har else None
        ),
        record_har_content='omit',
        minimum_wait_page_load_time=0.5,
        wait_for_network_idle_page_load_time=1.0,
    )
    browser_session = BrowserSession(browser_profile=browser_profile)

    # 3. Knowledge Store & Exploration Config
    site_profile = SiteProfile.from_file(args.profile) if args.profile else None
    config = ExplorationConfig(
        environment=site_profile.environment if site_profile else 'production',
        site_profile=site_profile,
        max_steps=args.max_steps,
        max_states=args.max_states,
        storage_dir=str(KNOWLEDGE_STORAGE_DIR),
        enable_vector_retrieval=enable_vector,
        enable_vector=enable_vector,
        reuse_validated_workflows=not args.no_replay,
        enable_planner=(not is_llm_mode and not args.no_planner),
        planner_force_llm=args.force_llm,
        vision_mode=effective_vision,
        enable_precommit=enable_precommit,
        fast_mode=is_fast_mode,
        target_section=args.section,
        exploration_mode=mode,
        pause_on_challenge=True,
        require_confirmation_for_consequential=True,
        defer_ambiguous_submissions=not args.allow_forms,
        allow_credentials=args.allow_forms,
        authorized_hostnames=[start_domain],
    )

    knowledge_store = WebsiteKnowledgeStore(
        storage_dir=KNOWLEDGE_STORAGE_DIR,
        enable_vector=enable_vector,
    )

    # 4. Persistent Exploration Agent
    agent = PersistentExplorationAgent(
        task=task,
        llm=llm,
        browser_session=browser_session,
        knowledge_store=knowledge_store,
        config=config,
        enable_replay=not args.no_replay,
        agent_kwargs={
            'use_vision': (effective_vision == 'always'),
            'vision_detail_level': 'low',
            'llm_screenshot_size': (512, 384),
            'max_clickable_elements_length': 2500,
            'max_history_items': 6,
            'use_thinking': True,
            'use_judge': False,
        },
    )

    run_exit_code = 0
    try:
        print(">> Launching exploration lifecycle...\n")
        _ = await agent.run(max_steps=args.max_steps)

        summary = agent.instrumentation.exploration_summary
        status = summary.status if summary else 'failed'
        print("\n" + "=" * 65)
        if status == 'completed':
            print("  🎉 Exploration Run Completed!")
        elif status == 'interrupted':
            print("  ⚠️ Exploration Run Partially Completed (Interrupted)!")
        else:
            print("  ❌ Exploration Run Failed!")
        print("=" * 65)

        if summary:
            print(f">> Run ID: {summary.run_id}")
            print(f">> Discovered Page States: {summary.discovered_states_count}")
            print(f">> Unique Canonical States: {summary.unique_canonical_states_count}")
            print(f">> Duplicate Observations: {summary.duplicate_observations_count}")
            print(f">> Newly Explored Transitions: {agent.instrumentation.newly_explored_transitions_count}")
            print(f">> Verified Outcomes: {agent.instrumentation.verified_outcomes_count}")
            print(f">> State Changes Observed: {agent.instrumentation.observed_state_changes_count}")
            print(f">> Executed Unverified: {agent.instrumentation.unverified_actions_count}")
            print(f">> Failed / Browser Failures: {agent.instrumentation.browser_execution_failures_count}")
            print(f">> Blocked / Deferred Actions: {agent.instrumentation.blocked_actions_count}")
            print(f">> Reused Transitions (0 LLM calls): {agent.instrumentation.reused_transitions_count}")
            print(f">> LLM Calls Saved: {agent.instrumentation.llm_calls_saved}")
            print(f">> Total Exploration Steps: {summary.total_steps}")
            print(f">> Status: {summary.status}")

        if status == 'failed':
            run_exit_code = 1

        # 5. Export Observation Dataset for Downstream QA Agents
        timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        export_file = Path(args.export) if args.export else (
            DATASETS_EXPORT_DIR / f"dataset_{summary.run_id[:8] if summary else 'run'}_{timestamp_str}.json"
        )
        print(f"\n>> Exporting observation dataset to:\n   {export_file}")
        dataset = agent.export_dataset(file_path=export_file)
        print(f"   ✓ Exported {len(dataset.page_states)} page states, {len(dataset.elements)} interactive elements, "
              f"{len(dataset.transitions)} action transitions, and {len(dataset.snapshots)} state snapshots.")

        # 6. Export Comprehensive Markdown Report for Downstream QA & Automation Agents
        report_file = Path(args.report) if args.report else export_file.with_suffix('.md')
        print(f">> Generating downstream agent exploration report to:\n   {report_file}")
        report_path = export_markdown_report_file(dataset, report_file)
        print(f"   ✓ Generated comprehensive report: {report_path.name} ({report_path.stat().st_size} bytes)")

        # 7. Verify Offline Loading across all collections
        print(">> Verifying offline dataset readability without browser or LLM...")
        loaded = ObservationDataset.load_from_json(export_file)
        assert len(loaded.page_states) == len(dataset.page_states), "Page states count mismatch"
        assert len(loaded.elements) == len(dataset.elements), "Elements count mismatch"
        assert len(loaded.transitions) == len(dataset.transitions), "Transitions count mismatch"
        assert len(loaded.snapshots) == len(dataset.snapshots), "Snapshots count mismatch"
        print(f"   ✓ Successfully verified offline dataset loading! Schema version: {loaded.schema_version} (all collections verified)")

    except Exception as e:
        print(f"\n❌ Error during exploration run: {e}")
        import traceback
        traceback.print_exc()
        run_exit_code = 1
    finally:
        if args.storage_state:
            try:
                await browser_session.export_storage_state(args.storage_state)
            except Exception as e:
                print(f">> Could not save storage state: {e}")
        print("\n>> Cleaning up browser resources...")
        await browser_session.kill()
        print(">> Browser session terminated cleanly.")

    return run_exit_code


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
