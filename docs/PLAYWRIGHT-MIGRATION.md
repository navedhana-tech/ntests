# Moving the web agents from browser-use to Playwright

Status: **browser-use is removed** (phase 5, 2026-12-12, on `desktop-ui`). Still to do: phase 4's benches that need the local model.

## Why

browser-use is a vendored fork (about 68k lines, more than ntests' own code). It is Chromium-only, its browser sessions
don't close on Linux, it used to send usage data to PostHog by default, and every upgrade is a hand merge of our patches.
Playwright is already a dependency (`playwright==1.57.0`). It drives Chrome, Edge, Firefox and WebKit through the
browsers' own input events, has no usage tracking, and records a full trace of each run (the page before and after
every action, network and console), which makes much stronger bug evidence.

## What the end state looks like

- **One web driver**, built on Playwright, behind the existing contract (`drivers/base.py`, `docs/DRIVERS.md`). No agent
  imports Playwright or browser-use: the learner, the functional tester, the judge and the specialists only see `Driver`.
- **The real browser by default:** installed Chrome or Edge (`channel`), new headless mode or a visible window, a profile
  kept per project, the project's language and time zone. The bundled Chromium is only a fallback.
- **One browser, a context per agent:** agents working side by side, or one agent per user role, each get their own
  isolated context with its own cookies, its own pointer and its own keyboard focus.
- **A trace per run**, kept with the run's evidence and linked from each finding.
- **`vendor/browser_use` deleted**, with the dependencies only it needed.

## What depends on browser-use today

| Where | What it uses | Replacement |
|---|---|---|
| `drivers/web.py` (1,964 lines) | `BrowserSession`, `DomService` (reading the page's controls), `Tools` (its action registry), `FileSystem`, tab events | The Playwright driver (phases 2 and 3) |
| `exploration/precommit.py` | Browser events: navigate, new tab, browser error | Playwright's `page` and `context` events |
| `exploration/state_engine.py` | The `BrowserStateSummary` type | `PageView` from `drivers/base.py` |
| `learning_agent/learning_agent.py`, `next_step_decider.py` | `ActionLoopDetector`, `compute_action_hash` (only the list of recent action hashes is used) | About 20 lines of our own |
| `learning_agent/browser_actions_kinds.py` | `_detect_from_attributes` (what kind of value a field wants) | A copy of that one function, keeping its MIT notice |
| `llm/inference.py`, `learning_agent/llm_advisor.py` | `ChatOpenAI` and its message types | The `openai` package directly; it is already a dependency |
| `cli.py` (`qa doctor`) | Starts a `BrowserSession` to check a browser starts | Start Playwright with the same channel the runs use |
| `backend/ntests/health.py` (`find_browser`) | Looks where browser-use looks | Look where Playwright looks for its channels |

The safety gate's action names (`select_dropdown`, `upload_file`, `send_keys`, `go_back`...) are plain strings in
`GATE_NAMES`. They stay as they are, so no safety rule changes.

## Phases

Each phase ships on its own, leaves every test passing, and can stop there.

### Phase 0: pin today's behaviour (before changing anything)

1. Record today's numbers with the browser-use driver: the site bench, the interaction bench (widgets, 16 of 17 today),
   the sector sites, the hidden-elements site, the reach bench and the read-only real-site run.
2. Make the driver a test parameter. The tests that call `start_web_driver` (`test_browser_control`,
   `test_human_actions`, `test_actionability`, `test_page_visibility`, `test_agent_cursor`, ...) run against both drivers,
   with the Playwright side marked `xfail` where it isn't there yet. The `xfail` list is the to-do list for phases 2 and 3,
   and it may only shrink.

**Done when:** the baseline numbers are written down and the parametrized tests run in CI.

#### Baseline (done 2026-12-12, browser-use driver)

From the last bench rounds in `workspace/` (9 and 10 December), and the specialist bench run again on 12 December:

| Bench | Baseline |
|---|---|
| Functional (chain, admin; later visits and first visit) | 7 of 7 and 5 of 5 planted bugs found, 0 false alarms |
| API (chain, admin) | 4 of 4 and 4 of 4, 0 false alarms |
| Interaction, mouse | 20 of 21 widgets used; 16 or 17 of 17 bugs found; 0 false alarms |
| Interaction, keyboard only | 16 of 21 widgets used; the rest are accessibility findings |
| Accuracy (chain, admin) | pages 100 and 100; understanding 100 and 66.7; outcomes right 100 and 100 |
| Specialists | accessibility 3 of 3, speed 2 of 2, visual 2 of 2, security 6 of 6; 0 false alarms |

The site bench and the read-only real-site run need the local model and the network; run them before phase 4.

The six real-browser test files (`test_actionability`, `test_approvals`, `test_browser_actions_more`,
`test_browser_control`, `test_page_quality`, `test_page_visibility`) now run on both drivers through
`qa_agents/tests/web_drivers.py`. On the first run, every browser-use case passed. 32 Playwright cases failed; they are
listed in `NOT_YET` in that file as strict expected failures, grouped as:

| Gap | Cases |
|---|---|
| Reading: iframes, open shadow roots, whole page, nameless controls, row text, canvas, hidden links, items, structure, entities, widgets | 14 |
| Covered controls: a refusal naming the cover, closing a notice with a way out | 5 |
| Forms: check before action, required fields, field problems, text around fields | 5 |
| Acting: drag, double and right click | 3 |
| Downloads, new tabs, script navigation, alerts in the reply, status line | 5 |

`test_saved_session.py` tests browser-use's own storage loading; it moves to phase 1 with `storage_state`.

### Phase 1: launch a real browser

1. In `start_playwright_driver`, default to `chrome`, then `msedge`, then the bundled Chromium. Use the new headless mode.
2. Keep a profile per project (`launch_persistent_context`), and set language, time zone and location from the project.
3. Offer `connect_over_cdp` to a browser the person already has open, for the most realistic rendering.
4. Turn tracing on for every run, saved next to the run's log.
5. Move `qa doctor` and `health.py` to Playwright's own check.

**Done when:** a side-by-side screenshot test on the bench sites and one heavy public shop page (read-only, polite
pace) looks the same through both drivers.

#### What was done (2026-12-12)

1. Done. With no browser named, `start_playwright_driver` opens Chrome, else Edge, else the bundled Chromium through its
   `chromium` channel (the new headless mode, not the headless shell). `qa doctor` on the owner's machine: "chrome
   starts headless".
2. Changed: no persistent profile. `keep_session=<file>` loads the project's session file and writes it back on close,
   which is what carries a login over (`test_saved_session` runs on both drivers). A profile would also keep caches and
   consent state between runs, which makes runs less repeatable. Language and time zone were already parameters; they
   are wired to the project in phase 4, when the learner starts using this driver.
3. Done: `cdp_url`. It works in a tab of its own in the person's browser: only that tab is guarded, only the site's own
   cookies are saved or cleared, no trace is kept, and close() closes only that tab (tested).
4. Done in the driver: `trace_path`, saved on close (tested). Each run passes its path in phase 4.
5. Done: `qa doctor` starts Playwright; `health.py` looks where Playwright looks.

Side by side, same 1280 × 800 viewport (scratchpad script, not kept in the repo):

| Page | Screenshots differ | Controls, browser-use / Playwright |
|---|---|---|
| Clinic, blog, news, shop, chain bench sites | 0.0% each | 5/5, 10/10, 5/5, 12/12, 9/9 |
| meesho.com home page (one visit each, nothing clicked) | 0.0% | both got the site's "Access Denied" page |

Meesho refuses both headless drivers alike, so that wall comes from the site's bot protection, not from Playwright's
rendering. ntests doesn't try to get past it; `cdp_url` with the person's own Chrome is the way to see such a page as they do.

### Phase 2: read the page as well as browser-use does (the main risk)

browser-use's `DomService` decides what counts as a control: paint order (what is covered), clickable elements without a
role (pointer cursor, click listeners), cross-origin frames and open shadow roots, the whole page rather than the
viewport. The knowledge layer keys controls by what this reader returns, so **a different reader means existing site
memories stop matching.**

1. Bring `CONTROLS_JS` in `web_playwright.py` up to the same rules. Frames come from Playwright's frame API, which also
   reaches cross-origin frames.
2. Add a comparison test that reads every bench page with both readers and compares the controls by the knowledge
   layer's own key (`component_name` and attributes). Differences are fixed or accepted one by one, in the test.
3. Also read what `_read_view` adds: texts, items, widgets, hidden links, errors, CAPTCHA, downloads.

**Done when:** the comparison test passes on every bench page, and a learned site replays its flows with the
Playwright driver without learning again.

#### What was done (2026-12-12)

1. The reader is `drivers/web_read.py`: browser-use's own rules for what counts as a control (its
   `ClickableElementDetector` and its serializer's containment filter), as one page script that works in every engine.
   Click listeners are noted by an init script as the page adds them, since a page script can't ask Chrome for them.
   Open shadow roots and same-site iframes are read by the script; iframes of another site, frame by frame through
   Playwright. The page survey (`_SURVEY_JS`), the page evidence and the shared naming and form scoping
   (`finish_controls`) moved there too, so both drivers use the same code.
2. `qa_agents/tests/test_reader_parity.py` reads the 8 sector bench sites and every page they link to (50 pages, 423
   controls) with both drivers. Before: 323 keys matched, 100 were missing and 27 were extra. Now all 423 match.
3. Done through the shared survey: texts, items, widgets, entities, structure, hidden links, canvases, CAPTCHA, what an
   alert said, downloads.

12 of the 32 to-do cases now pass and are off `NOT_YET`. What is left is acting (phase 3), plus loading the whole of a
long page.

Not done yet: replaying a learned site's flows through the Playwright driver. The learner only starts using this driver
in phase 4, so the replay check moves there.

### Phase 3: do everything the browser-use driver does

What `web.py` has that `web_playwright.py` doesn't yet:

| Area | Methods |
|---|---|
| Keyboard-only mode | `focus_walk`, `take_keyboard_findings`, Tab reach and use |
| Forms | `field_problems`, `text_around_fields`, `clear_fields`, `check_before_action`, read-back with its fallbacks, dates typed part by part |
| Tabs and windows | `switch_target`, `back_to_first_tab`, following a new tab or popup |
| Long pages | `load_whole_page`, `scroll_to_end` |
| The API side of a page | `send_again`, `read_json`, `place_refusal` |
| Seen by people watching | `show_status` |
| Vision | clicking a canvas by sight |
| Gaps | `take_gaps` |

Move each piece into its own module under a `drivers/web/` package as it is ported (`launch.py`, `read.py`, `act.py`,
`keyboard.py`, `forms.py`, plus the existing `web_audit.py` and `web_layout.py`). The large-file problem goes away with
it, without a refactor of its own.

**Done when:** the phase 0 `xfail` list is empty and the Playwright driver matches the baseline numbers.

#### Done so far (2026-12-12)

The phase 0 `xfail` list is **empty**: every browser test passes on both drivers.

- `drivers/web_checks.py` holds what both drivers do on top of three small primitives (`_live_state`, `_page_eval`,
  `_press_at`, plus `_key`, `_fingerprint` and `_type_into` for the keyboard). It covers:
  - the readiness check before every control action: the fields a submit sends, a control that isn't ready yet, and a
    cover named and never pressed through, or closed first when it has a way out the gate allows;
  - `field_problems`, `text_around_fields`, `clear_fields`, `check_before_action` and the status line;
  - `send_again`, `read_json` and `focus_walk`;
  - keyboard-only mode and its findings.

  It was moved out of `web.py`, so the code is shared, not copied. The hit-test scripts now ask the element's own
  document, so a control inside an iframe is judged in its frame.
- The Playwright driver has gained:
  - aiming as a person does (wheel to it, a point of its own box, or its label), drag (pointer and HTML5), and double and
    right click;
  - `scroll_to_end` and `load_whole_page`;
  - new tabs and popups followed, downloads saved to a folder, and `place_refusal`;
  - controls in other sites' iframes;
  - date and time fields typed part by part.

  The gate now judges an opened page, and each page load, as a link to that page, the way the browser-use driver does.
  It used to judge them from `about:blank`, which refused pages like `/transfer` that browser-use allows.
- Drag is judged at both ends in `Driver.gate`, for every driver.

Then (the same day):
- Choosing an option with the arrow keys and reading a value back moved into `web_checks.py` too (`_select`, `_read_back`,
  and a `_point` primitive). When a typed value doesn't land, the Playwright driver now retries the same way: pasted, then
  key by key.
- Playwright gained tabs (`switch_target`, `back_to_first_tab`, each new page opened from the first tab) and clicking a
  canvas where the vision model points.
- It also lists the actions under browser-use's names (`send_keys`, `go_back`, `wait`, `input` and so on), because the
  planner only offers those. Enter in an empty field waits, as a submit button does, and "scroll up" scrolls up.
- `downloads_path` is kept, so files land in the project's folder.
- `qa_agents/tests/test_web_acting.py` checks a choice, read-back, a new tab and a canvas on both drivers.

Moved to phase 4:
- **Bench rerun:** the benches start the browser-use driver directly and need the local model, so they can only be
  compared once phase 4's switch is in.
- **Package split:** while `web.py` exists, a `drivers/web/` package would clash with it, so the new modules sit beside it
  as `web_*.py`. The split happens when `web.py` goes, in phase 5.

### Phase 4: switch over

1. Make Playwright the default. Keep `QA_WEB_DRIVER=browser-use` for one release, in case a site regresses.
2. Replace the remaining uses outside the driver (the table above).
3. Re-run every bench and the read-only real-site run against the baseline.

**Done when:** the benches match or beat the baseline, and one release has gone out without anybody needing the switch.

#### Done so far (2026-12-12)

1. **Playwright is the default.** Every run (learning, functional tests, the specialists, the specialist bench) starts its
   browser through `drivers/web_start.py`, which reads `QA_WEB_DRIVER`: `playwright` by default, `browser-use` to go back.
   Firefox and WebKit still choose a `<select>` option with `select_option`, as their native list is out of the page's reach.
2. **Uses outside the driver:**
   - Replaced:
     - `ActionLoopDetector` is now `VisitLoops` in `next_step_decider.py`, about 20 lines.
     - `_detect_from_attributes` is copied into `browser_actions_kinds.py` with browser-use's MIT notice.
     - `qa_agents/exploration/__init__.py` no longer imports `precommit.py` and `state_engine.py`, which only `web.py` uses.
     - With these, the Playwright driver and the learning agent's decisions import without browser-use.
   - Already done in phase 1: `qa doctor` and `backend/ntests/health.py`.
   - **Not done:** `ChatOpenAI` in `llm/inference.py` and `llm_advisor.py`. Swapping it changes how every model answer is
     asked for and parsed, so it waits until it can be checked against the local model. It also has to wait for
     `web.py`, whose `extract` action takes that client.
3. **Benches:**
   - Specialists on the Playwright default: accessibility 3 of 3, speed 2 of 2, visual 2 of 2, security 6 of 6, no false
     alarms. The same as the baseline.
   - Functional, API, interaction and accuracy need the local model. They are still to be run, with and without
     `QA_WEB_DRIVER=browser-use`.

Found on the way: `agents/vendor/browser_use/` had no copy of browser-use's MIT `LICENSE`, which the licence asks to be kept
with copies. It is there now (taken from browser-use's own repository), and goes with the folder in phase 5.

### Phase 5: remove browser-use

1. Delete `vendor/browser_use`, the `QA_WEB_DRIVER` switch and the browser-use path in `paths.py`.
2. Remove the dependencies only browser-use needed. Likely candidates: `bubus`, `cdp-use`, `posthog`, `markdownify`,
   `tiktoken`, `uuid7`, `portalocker`, `pydantic-settings`. Check each with `deptry` before removing it.
3. Update `DRIVERS.md`, `ARCHITECTURE.md`, `setup.ps1` and the CI job, which can then run the agent tests on Linux.

**Done when:** nothing imports `browser_use`, and CI passes.

#### What was done (2026-12-12)

Started before phase 4 had a release behind it: the old driver was not kept for one, and `QA_WEB_DRIVER` is gone with it.

1. **The model client is our own** (`llm/chat.py`), in place of browser-use's `ChatOpenAI`:
   - It sends what that sent for our calls. Against a fake server, the request bodies were byte for byte the same, for
     text and for a screenshot.
   - The schema is shaped by browser-use's `SchemaOptimizer`, copied with its MIT notice into `llm/schema.py`. It gives
     the same schema for all 13 answer types.
   - The reply is read with the same tolerance: out of a code fence, a trailing comma mended, an answer cut off by its
     token budget closed. `tests/test_chat_model.py` keeps that.
   - Not checked against the local model itself.
2. **Deleted:**
   - `vendor/browser_use` and `drivers/web.py`.
   - `exploration/precommit.py` and `exploration/state_engine.py`, which only `web.py` used.
   - The `--allow-scripts` option. Only browser-use's `evaluate` action used it, so the gate now refuses `evaluate` as an
     action it has not reviewed.
   - The tests of those, the browser-use telemetry test, and the reader comparison of the two drivers.
3. **Moved:**
   - The browser tests run on the Playwright driver alone.
   - Tests of the driver's own logic use `offline_driver()` (`tests/web_drivers.py`), the driver with no browser behind it.
4. **Found on the way and fixed:**
   - An uploaded file is read back, and put into the field directly when the chooser left it empty, as `web.py` did.
   - `files_dir` is set on the driver, where the learner makes its sample files for file fields. Since phase 4 it had none,
     so a file field was left empty, and the wrong-file check could not make its file.
5. **Dependencies:** removed 18 that only browser-use used, and the `vector` and `providers` extras.
   - Removed: aiohttp, anyio, bubus, cdp-use, click, markdownify, numpy, portalocker, posthog, pydantic-settings, pyotp,
     python-docx, python-dotenv, requests, tiktoken, typing_extensions, uuid7, websockets.
   - `openai` and `playwright` bring what they need themselves.
6. **CI** still runs the agent tests on Windows, the app's own platform. Linux would now work for the browser too, but it
   has not been tried.

Not done:
- The benches that need the local model: functional, API, interaction and accuracy.
- The architecture diagram (`docs/architecture/`) still shows browser-use. It is generated, so it needs redrawing.
- `drivers/web_playwright.py` is still one module beside `web_checks.py` and `web_read.py`. It was never split into a
  `drivers/web/` package, as nothing needs that yet.

## Making the driver usable by any agent, for any task

- **One door.** Agents only call the `Driver` contract. A test fails if a file outside `drivers/` imports Playwright.
- **Self-describing.** `capabilities()` lists every action with its parameters, so an LLM-driven agent is shown exactly
  what it can do. The list becomes the contract's `ACTIONS` plus the web driver's own (`hover`, `drag`, `double_click`,
  `right_click`, `long_press`, `scroll_to_end`). browser-use's file and PDF actions (`write_file`, `save_as_pdf`...) are
  dropped; no agent uses them.
- **Same safety for every action.** New actions go through `gate()` and stay refused until they are reviewed in
  `action_refusal`, as today.
- **Evidence by default.** Every run has a trace, every finding points at its step in the trace.
- **Agents in parallel.** One browser, a context each, with its own pointer, focus and storage.
- **Agents outside Python** (protocol version 2) are out of scope here. If they need the browser later, the driver can be
  offered to them over the protocol, but nothing in this plan depends on that.

## Risks

| Risk | What protects against it |
|---|---|
| The new reader sees different controls, and site memories stop matching | The phase 2 comparison test, and replaying a learned site without learning again |
| A site behaves differently in Playwright | The real browser by default (phase 1), the side-by-side screenshots, and the one-release switch back |
| Smart App Control blocks Playwright's bundled Node.js driver | It already runs for the reach specialists; check it on a machine with Smart App Control on before phase 4 |
| The work runs alongside the engine worktrees (p4/p5/p6) | Phases 2 and 3 only touch `drivers/`; the agents don't change until phase 4 |

## Not in this plan

- Getting past sites that block automated browsers. A site's bot wall is the site's decision; ntests reports it and
  asks the client to let the test browser through on their own test environment.
- Android, iOS or desktop drivers. They fit the same contract later.
