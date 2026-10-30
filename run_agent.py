import asyncio
import os
import sys
from pathlib import Path

# Fix Windows console UTF-8 output encoding for emojis and non-ascii text
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# Ensure the parent directory is on sys.path so 'browser_use' can be imported directly
workspace_dir = Path(__file__).parent.resolve()
parent_dir = workspace_dir.parent.resolve()
if str(parent_dir) not in sys.path:
    sys.path.insert(0, str(parent_dir))

from browser_use import Agent
from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.llm.openai.chat import ChatOpenAI


# ==========================================
# 1. Local LLM Configuration (llama-server)
# ==========================================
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

# ==========================================
# 2. Project-Local Storage Configuration
# ==========================================
DATA_DIR = Path(os.getenv('BROWSER_USE_DATA_DIR', str(workspace_dir.parent / 'browser_use_data'))).resolve()
BROWSER_STORAGE_DIR = DATA_DIR / 'browser'
USER_DATA_DIR = BROWSER_STORAGE_DIR / 'user_data'
DOWNLOADS_DIR = BROWSER_STORAGE_DIR / 'downloads'
RECORDINGS_DIR = BROWSER_STORAGE_DIR / 'recordings'
TRACES_DIR = BROWSER_STORAGE_DIR / 'traces'
AGENT_STORAGE_DIR = DATA_DIR / 'agent'
CONVERSATIONS_DIR = AGENT_STORAGE_DIR / 'conversations'

for d in (USER_DATA_DIR, DOWNLOADS_DIR, RECORDINGS_DIR, TRACES_DIR, CONVERSATIONS_DIR):
    d.mkdir(parents=True, exist_ok=True)

# ==========================================
# 3. Browser Configuration
# ==========================================
browser_profile = BrowserProfile(
    headless=False,       # Set to True if you prefer running in background
    keep_alive=False,     # Keep browser open after completion if True
    user_data_dir=USER_DATA_DIR,
    downloads_path=DOWNLOADS_DIR,
    record_video_dir=None,  # Set to RECORDINGS_DIR if video recording is desired
    traces_dir=TRACES_DIR,
)

# ==========================================
# 4. Agent Task Definition
# ==========================================
DEFAULT_TASK = "Go to https://www.saucedemo.com/?utm_source=chatgpt.com explore this website and perform end to end testing"


async def main():
    if '--explore' in sys.argv or '-e' in sys.argv:
        from run_exploration import main as exploration_main
        sys.argv = [a for a in sys.argv if a not in ('--explore', '-e')]
        await exploration_main()
        return

    task = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TASK
    print(f">> Starting Browser Agent with task:\n   '{task}'\n")
    print(f">> Connected to Local LLM at: {LOCAL_LLM_BASE_URL} (Model: {LOCAL_LLM_MODEL})")
    print(f">> Project Storage Directory: {DATA_DIR}\n")

    browser_session = BrowserSession(browser_profile=browser_profile)

    agent = Agent(
        task=task,
        llm=llm,
        browser_session=browser_session,
        use_vision=True,                    # Enable multimodal vision
        vision_detail_level='low',          # Efficient token count for local LLM
        llm_screenshot_size=(512, 384),     # 512x384 keeps vision tokens compact (~800 tokens)
        max_clickable_elements_length=2500, # Balanced DOM context
        max_history_items=6,                # Kept compact for 8192 context window (must be > 5)
        use_thinking=False,                 # Direct actions for small models
        use_judge=False,                    # Avoid secondary LLM judge calls
        save_conversation_path=CONVERSATIONS_DIR,
    )

    try:
        history = await agent.run(max_steps=10)
        print("\n" + "=" * 50)
        print("Agent Execution Completed!")
        print("=" * 50)

        # Save history to project data folder
        history_file = AGENT_STORAGE_DIR / 'history.json'
        history.save_to_file(history_file)
        print(f">> Full execution history saved to: {history_file}")

        final_result = history.final_result()
        if final_result:
            print(f"\nFinal Result:\n{final_result}\n")
    except Exception as e:
        print(f"\nError during agent run: {e}")
    finally:
        await browser_session.kill()


if __name__ == '__main__':
    asyncio.run(main())
