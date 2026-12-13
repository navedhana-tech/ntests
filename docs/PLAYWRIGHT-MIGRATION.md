# Moving the web agents from browser-use to Playwright

Status: **browser-use is removed** (phase 5, 2026-12-12, on `desktop-ui`). The fixes the benches called for since are under
"After phase 5".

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

Not done at the time (both done since, below):
- The benches that need the local model: functional, API, interaction and accuracy.
- The architecture diagram (`docs/architecture/`) still showed browser-use. It has been redrawn.
- `drivers/web_playwright.py` is still one module beside `web_checks.py` and `web_read.py`. It was never split into a
  `drivers/web/` package, as nothing needs that yet.

#### After phase 5 (2026-12-12)

The model benches, run once phase 5 was in, found two faults, and both are fixed:
- **The page reader dropped what the network calls need.** `observe()` gave only the calls since the last page load,
  without their ids and bodies. The API catalog skips a call with no id, so the API bench learned no endpoints and found
  0 of 4 bugs. The judges' "added and shown" and "total went up" checks compare calls from before and after an action,
  which cost the functional admin bench 3 of its 5. The reader now gives every call as recorded, as browser-use did.
- **Call ids were Python object ids.** Those are reused once a request is freed, so a later call could be taken for one
  already catalogued. Each call now gets its own number.

browser-use's ways of finding elements that the reader still lacked are now in `web_read.py`:
- **Finding a control again after the page re-rendered** (`same_control`). A script that redraws a list between reading
  and acting used to leave the agent with "no longer on the page". The control is now matched in the page as it is, by
  browser-use's five levels: its whole fingerprint (its tag path, lasting attributes and name), the same without passing
  class words like `is-focused`, its XPath, its name when one control of its tag has it, and a lone id, name or label.
  One rule is added: a control in a table row only matches in the same row, so once a row is deleted, the next row's
  Delete is never pressed in its place.
- **Paint order** (`hiddenBehind`). A control wholly under something opaque drawn above it, like the page under a modal's
  backdrop, is left out, as browser-use leaves it out. Hit testing at five points of the control stands in for
  Chrome's paint order, which a page script can't read.

What a person watching a headed run sees:
- **Each agent in its own colour** (`cursor.AGENT_COLORS`): learning, functional and each specialist. The colour is used
  for the pointer and its name tag, a ripple on each press, a box around the control about to be used (named with what
  it will do), and the agent's lines in the transcript.
- **A transcript** at the foot of the page: the agent's last five lines, newest in bold. It is the old one-line status,
  kept as lines.
- **None of it is seen by the agent.** The pointer, the box and the transcript are hidden for every screenshot, so the
  model and the visual checks see the site alone. The transcript stays outside the page's body, so it is never read as
  page text.

Actions a tester uses, added: **forward**, **reload** and **close a tab**. Reload is refused when the page on screen
answered a form post (`RELOAD_SENDS_THE_FORM_AGAIN`), as reloading sends the form again. The full list is now: click,
tap, double click, right click, long press, hover, drag, type, clear, keys, select, check, upload, scroll, scroll to the
end, swipe, back, forward, reload, open a URL, wait, switch tab and close tab. Downloads are kept and dialogs answered
as they come. The model's own short list (`context_builder.LLM_ACTIONS`) is unchanged: a small model uses those well, and
every other action is in the driver's `capabilities()` for any agent or replay that needs it.

The benches now take `--pace` (default `fast`, as the baselines ran). A headed run at human pace is several times slower.

CI runs the agent tests on Windows, Linux and macOS. On Linux, `playwright install --with-deps` adds the system
libraries Chromium needs (such as libasound). The Linux suite passed in WSL Ubuntu (522 passed). macOS has not been run
locally.

A field inside a same-origin iframe could not be typed into: the focus check read the page's own `activeElement`, which
is the iframe holding the field, not the field. The checks that run on a control now use the control's own document.
The interaction bench's feedback form, which sits in an iframe, was never used before this fix.

Bench results with these changes, headed at fast pace, against the browser-use baselines:

| Bench | browser-use | Playwright |
|---|---|---|
| API, chain | 4 of 4, 0 false alarms | 4 of 4, 0 false alarms |
| API, admin | 4 of 4, 0 false alarms | 4 of 4, 0 false alarms |
| Functional, chain | 7 of 7, 0 false alarms | 7 of 7, 0 false alarms |
| Functional, admin | 5 of 5, 0 false alarms | 5 of 5, 0 false alarms |
| Functional, admin, first visit | 5 of 5, 0 false alarms | 5 of 5, 0 false alarms |
| Interaction, mouse | 20 of 21 widgets used; 16 and 17 of 17 bugs found; 0 false alarms | 19 of 21 used; 16 of 17 found (17 in an earlier run); 0 false alarms |
| Interaction, keyboard only | 16 of 21 widgets used | 16 of 21 used; 14 of 17 found; 0 false alarms; 4 of 4 mouse-only widgets reported |

The canvas button needs a vision model. The local model for these runs was started without its vision file, so the
canvas was reported as a coverage gap, as designed, where the baselines ran with vision. That is the one widget fewer
used, with the keyboard too.

The benches also found three faults in the agents, now fixed, each with a test that fails without its fix:

- A page that echoes its own form ("Thanks for your feedback, <email>") was recorded as showing a value typed on
  another page, which made "Saved and shown" cases that could not pass. A value also typed on the page itself is no
  longer taken as another page's record.
- A flow run after its setup flow (sign up, then confirm with the mailed code) reloaded its own saved address. That
  address held the `?email=` of an account made during learning, whose code had expired, so the placeholder code was
  typed and the site answered 422. A flow now reloads the address it is on when that is its page, and does not reload
  at all when nothing it typed is still in the boxes. And a flow that types a one-time code now always has the form
  that sent the code run before it, whether or not the page's address names the account. While learning, a code page
  opened in a new visit had no sign-in waiting for it, so the authenticator code was always refused; the agent now sends
  the form that leads there first, as a person does.
- The iframe focus fault described above.
- At fast pace the pointer reached a control in three jumps, so a menu that opens only on a pointer moving over it
  (hover intent) opened in 3 of 5 tries. The pointer now lands with a few small moves, as a hand does: 5 of 5.
- A flow of the browser's own, like going back, was given a "Needs what it needs" case, but it asks the site nothing,
  so nothing can refuse it. Those cases are now made only for flows that end on a control of the site.
- Every day of a calendar that the answer left out was its own bug (17 reports for one fault). Answers that leave out
  what was entered are now one bug per endpoint, as "accepts what it should refuse" already was.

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
