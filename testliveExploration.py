import asyncio
import os
import sys
from pathlib import Path

# Ensure UTF-8 output
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

workspace_dir = Path(r"e:\Research_Proects\browser-kernal\browser_use").resolve()
parent_dir = workspace_dir.parent.resolve()
if str(parent_dir) not in sys.path:
    sys.path.insert(0, str(parent_dir))
if str(workspace_dir) not in sys.path:
    sys.path.insert(0, str(workspace_dir))

from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.llm.openai.chat import ChatOpenAI
from browser_use.exploration.adapter import PersistentExplorationAgent
from browser_use.knowledge.store import WebsiteKnowledgeStore

LOCAL_LLM_BASE_URL = os.getenv('LOCAL_LLM_BASE_URL', 'http://127.0.0.1:8080/v1')
LOCAL_LLM_MODEL = os.getenv('LOCAL_LLM_MODEL', 'Qwen3.5-4B-Q4_K_M.gguf')
LOCAL_LLM_API_KEY = os.getenv('LOCAL_LLM_API_KEY', 'not-needed')

llm = ChatOpenAI(
    model=LOCAL_LLM_MODEL,
    base_url=LOCAL_LLM_BASE_URL,
    api_key=LOCAL_LLM_API_KEY,
    temperature=0.1,
    use_json_object_response_format=True,
)

DATA_DIR = workspace_dir.parent / 'browser_use_data'
BROWSER_STORAGE_DIR = DATA_DIR / 'browser'
USER_DATA_DIR = BROWSER_STORAGE_DIR / 'user_data'
DOWNLOADS_DIR = BROWSER_STORAGE_DIR / 'downloads'

browser_profile = BrowserProfile(
    headless=True,
    keep_alive=False,
    user_data_dir=USER_DATA_DIR,
    downloads_path=DOWNLOADS_DIR,
    record_video_dir=None,
)

async def test_live():
    print(">> Initializing BrowserSession and WebsiteKnowledgeStore...")
    session = BrowserSession(browser_profile=browser_profile)
    store = WebsiteKnowledgeStore(storage_dir=DATA_DIR / 'knowledge', enable_vector=False)
    
    agent = PersistentExplorationAgent(
        task="Go to https://www.saucedemo.com/?utm_source=chatgpt.com explore the login page and log in as standard_user with secret_sauce",
        llm=llm,
        browser_session=session,
        knowledge_store=store,
        agent_kwargs={
            'use_vision': True,
            'vision_detail_level': 'low',
            'llm_screenshot_size': (512, 384),
            'max_clickable_elements_length': 2500,
            'max_history_items': 6,
            'use_thinking': False,
            'use_judge': False,
        }
    )

    print(">> Starting PersistentExplorationAgent.run(max_steps=5)...")
    try:
        history = await agent.run(max_steps=5)
        print(">> Execution completed successfully!")
        print(f"Discovered States: {agent.instrumentation.exploration_summary.discovered_states_count if agent.instrumentation.exploration_summary else 0}")
        print(f"Newly explored transitions: {agent.instrumentation.newly_explored_transitions_count}")
        print(f"Failed actions: {agent.instrumentation.failed_actions_count}")
        print(f"Reused transitions: {agent.instrumentation.reused_transitions_count}")
    finally:
        await session.kill()

if __name__ == '__main__':
    asyncio.run(test_live())
