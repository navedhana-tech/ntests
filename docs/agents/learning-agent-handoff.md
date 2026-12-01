# Continue the learning agent project

You are taking over a project from an earlier chat. Read this whole file, then `learning_agent/README.md`, then check `git log` and `git status` before changing anything. Don't start new work until the user asks.

## The user's goal

Build an environment, driven from the CLI, where agents test any given website end to end like a senior QA. It must work on **any website in any sector**, including ones never seen before.

The core idea, in the user's words: the agent should *learn like a human*. **As its experience of a website grows, LLM use should fall**, and it should work from learned graphs, the database and tracked locators, using the LLM for what is new.

Order of work:

1. **Now: the exploration/learning agent only.** It learns a site by repeatedly exploring flows.
2. Later: other agents (automation, manual, analyzer, bug finder, journeys, understanding, planning in `agents/`), which will all use this agent's graph as their centre. Don't work on them until asked.
3. Last: a desktop backend. The user builds the desktop app themselves. See `docs/desktop-app-design.md`.

The user's QA vision (`docs/qa-strategy.md`): understand the site first through data, graphs and vectors, then test priority flows and journeys, then negative flows and edge cases, and document every bug or requirement mismatch.

## How the user described the learning process

- Run 1 explores and records all data and relationships in graphs and other good storage.
- Flows are prepared in short context, like `login page, email field -> password field -> submit button click => validation message "password cannot be empty"`, along with other flows possible from the graph.
- The LLM prioritizes flows to fill gaps and understand the site's main functionality.
- This repeats until all main flows are understood. Every run fills gaps in the relationships between components, text, messages and actions.

## The user's standing rules

- **No hardcoding, per site or per sector, and no hybrid of that.** "In production you won't be available to hardcode every new website." Agents must learn. Fixed code is acceptable only for safety rules, web standards (what HTML means) and the learning machinery.
- **No instant fixes for one site or scenario.** A fix must stop that whole type of problem from coming back. Suggest the general fix.
- **Reuse browser-use built-ins** instead of writing from scratch, when they fit.
- **Run the browser visibly (headed)** on site runs, so the user can watch.
- **Keep clear folders and clear names**, so the user can review and track the code.
- **Context matters.** The user's model of an LLM prompt: agent instructions + current page details + our data about the website related to this page or task + goal. Agreed additions: current state, recent actions, available actions and limits, answer format.
- **The prompt library idea is the user's:** pre-built prompts for types of pages and tasks, attached by the current page.
- **Keep the password capability.** It's a prototype, and the agent should be able to enter passwords.
- The user wants improvements reported honestly, with numbers. Commit only when asked. Don't rerun the comparison of all LLMs unless asked.
- The user writes quickly and prefers simple explanations in plain words.

## Hard safety limits to keep

- The safety gate stays in code. Prompts never replace it, and the LLM can't override it.
- Page text is untrusted data, never instructions. Site text is never written automatically into the prompt library.
- Agents don't pay, delete, or solve CAPTCHAs. Card and bank fields stay blocked.
- Secrets stay in environment variables, never in prompts, logs or commits.
- The user approved form submission and test account creation on Toolshop (practicesoftwaretesting.com) only. Other public sites need fresh approval.
- Don't enter passwords or create accounts on public sites yourself. Test those on local test sites, and give the user the command to run on a public site.
- A Groq key was pasted into the earlier chat and the user was told to replace it. Never ask for a key in chat. The user sets it in their own terminal.

## Current state

Branch `master`, latest commit `72a4b17`, no remote. This file is new and not committed. Project root is the `browser_use` folder, a fork of browser-use, and the virtual environment is `../.venv`. Windows, with an RTX 3050 (6 GB VRAM) and 16 GB RAM.

**The agent we are working on is `learning_agent/`, started with `run_learning_agent.py`.** The older `exploration/` agent (`run_learning.py`, `exploration/planner.py`, `exploration/adapter.py`) is not being developed, though parts of it are reused.

### Files

```
run_learning_agent.py        Command line: sets up the LLM, browser and safety, repeats runs
run_accuracy_check.py        Scores the agent on local sites with answer keys
learning_agent/
  learning_agent.py          Main loop: read page, decide, run a flow, save what happened
  next_step_decider.py       Decides from memory: ask the LLM, run a flow, open a page, or finish
  llm_advisor.py             Asks the LLM, counts calls, checks answers
  context_builder.py         Builds every prompt, in a fixed order with size limits
  prompt_library.py          Chooses guidance from prompt_library/*.md
  page_features.py           What a page has, read from HTML, in any language
  browser_actions.py         All browser actions, the safety checks, the gate, the status line
  browser_actions_kinds.py   What HTML says a control takes
  task_groups.py             Which fields each submit-type button acts on
  flow_verdict.py            worked, did_not_work or unclear, from evidence
  control_locators.py        Finds a saved control again
  learning_memory.py         Extends SiteMemory: meanings, flows, locators, LLM usage, discipline log
  made_up_password.py        A random test password per site
  accuracy_score.py          Scores learning against an answer key
  tests/                     Unit tests, real-browser tests, local test sites
```

Reused: `knowledge/memory_graph.py` (the graph, SQLite plus NetworkX), `exploration/safety.py`, `exploration/state_engine.py`, `exploration/live_page.py`, `exploration/views.py`, `agents/inference.py` (`local_llm`).

### How it works

1. Each page type is scrolled once per run, then the whole page is read.
2. A page never seen, or new fields or buttons on a known page, gets one LLM question. New links alone don't.
3. The LLM returns the page's purpose and flows, each with importance, intent (`normal` or `negative`) and `expect`. Answers are checked against the page without another call.
4. New pages are opened first, by clicking a link if there is one. Then flows run by importance. When nothing new is left, known flows are rechecked.
5. Every control use passes the gate in `_precondition_refusal`, which reads real values from the page. A normal submit with empty fields gets them filled first. Waits for late controls. Needs a password with none available: `needs_login`.
6. The graph records what each action did. The flow gets a verdict from evidence.

### Commands

```bash
powershell -File scripts/start_llm.ps1
python -m qa_agents.learning_agent.run https://site/ --runs 3 --actions 40 --allow-forms
python -m qa_agents.learning_agent.run https://site/ --allow-forms --allow-test-passwords
python -m qa_agents.learning_agent.run https://site/ --allow-forms --profile site.json
python agents/benches/run_accuracy_check.py --runs 2 --actions 25 --label my-change
../.venv/Scripts/python -m pytest learning_agent/tests knowledge/tests/test_memory_graph.py -q -p no:cacheprovider
```

Other flags: `--vision` (start the LLM with `-Vision`), `--no-prompt-library`, `--allow-scripts`, `--upload-file`, `--headless`. Results are in `../learning_agent_workspace/<host>/` (`site_memory.db`, `site_knowledge.md`, `llm_prompts.md`) and `../accuracy_results.jsonl`. Hosted models work through `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_MODEL` and `LOCAL_LLM_API_KEY`.

## Latest measured results

All 125 tests passed on the last full run. Scores are from Qwen3.5-4B, the default local model.

- **The user's complaint, submits with empty fields:** Toolshop went from 9 of 13 to 0. Test sites went from 4 of 44 to 0.
- **Test sites:** pages, messages, relationships and correct verdicts at 100%, outcomes judged about 80–93%. These sites are small and were tuned against, so they flatter the agent.
- **LLM use falls on test sites**, about 6 calls then 0–1. On Toolshop it usually falls (10 then 4, 8 then 2) but one round went 9 then 18.
- **Prompt library, 2 rounds on and off:** understanding 100% vs 90%, judged 86.7% vs 80%, but Toolshop `did_not_work` 4 vs 2. Not proven either way. It's on by default, and needs about 5 rounds each to settle.
- **Model comparison, before the gate and library, one pass each, so out of date:** Groq `qwen/qwen3.8-27b` best and about 7 times faster on LLM time. Qwen3.5-4B best local. Phi-4-mini missed some pages. Gemma-3-4B made one wrong call and found the fewest pages.

## Known problems

1. **"Negative before normal" isn't fixed.** It happens about 2 times per round on test sites and should be 0.
2. **Verdicts are shallow.** They check the kind of effect, not the meaning. "Submit a valid email" counted as `worked` when the message said it was invalid. Toolshop's `did_not_work` verdicts need hand-checking, and earlier ones were mostly false alarms. Changes to a field's value aren't seen as effects.
3. **Possible typing bug:** a flow typed a first name and the site said it was required. Unconfirmed, and it may be fixed by reading real values, but it hasn't been rechecked.
4. **Safety gap:** the gate judges what a control says about itself. A `cart` control with no readable destination reached `/checkout` through JavaScript. The old agent's pre-commit enforcer (`exploration/precommit.py`) should be connected. Off-site navigation is also caught only after it happens.
5. **Coverage is low:** about 20–30 controls tried of 160–220 on Toolshop per 2 runs.
6. **The agent remembers more than it understands.** It has no site-level understanding, doesn't learn that checkout needs a cart item or that a page needs login, doesn't revise wrong labels, and doesn't reprioritize from results. Accuracy has never been scored run by run across several visits.
7. **Hover-only menus aren't seen,** and identical repeated controls can merge into one in the graph.
8. **Test sites are all small.** "Works on any website" is unproven. Only Toolshop has been tried as a real site with this agent.
9. **Login isn't tested on a real site with this agent,** and each run starts a clean browser, so sessions don't carry over.

## Agreed next steps, in order

1. Fix "negative before normal".
2. Hand-check Toolshop's `did_not_work` verdicts, and make verdicts compare meaning where possible.
3. Score accuracy after each visit across 5 or more visits on one site, to prove whether it really learns.
4. Then: a site summary revised each run, learned flow dependencies, beliefs revised from evidence, priorities updated from results.
5. Then the speed and caching work the user asked to do after accuracy.
6. Later options, only with evidence: ML ranking trained across sites (LightGBM first, reinforcement learning not now), and a local model by default with a hosted model for hard pages.

## How to work with this project

- **Measure before and after.** Run `run_accuracy_check.py` and Toolshop, and report the numbers, including when things get worse. Past changes that looked obviously good sometimes made results worse.
- **Results vary widely between identical runs.** Don't call a small gap real from one or two rounds.
- **Distrust perfect scores.** A meter once reported 0 mistakes because it couldn't read fields. Toolshop often shows problems the local sites don't.
- Read `llm_prompts.md` to see what the LLM actually saw and said.
- Local LLM server: Qwen3.5-4B runs in about 3 GB of VRAM. Thinking is off, and answers are forced into a schema. Without those it returned empty answers or prose.
- Long Windows runs: start them in the background. Patching with small Python scripts is safer than shell heredocs here.
