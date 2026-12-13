# Drivers

A driver is one platform behind one contract. The learner, the functional tester and the judge only talk to a `Driver`
(`agents/qa_agents/drivers/base.py`). Everything platform-specific, such as the DOM and the browser, lives in the
driver (`drivers/web_playwright.py` for the web).

## The contract

| Method | What it does |
|---|---|
| `open(target)` | Goes to a screen by its identity: a URL, an activity or a deep link. |
| `observe() -> Screen` | Returns what is on screen now. |
| `act(Action) -> ActionResult` | Does one action, once the safety gate allows it. |
| `capabilities() -> Capabilities` | Lists the actions the driver can do (name, params, whether it needs a control) and the signals it reports. |
| `signals()` | Returns what happened so far: `network` calls, `console` or `app_log`, `dialogs`, `crashes`, `timings`. |
| `screenshot()` | Returns the screen as base64. |
| `sign_out()` | Forgets the session. |
| `storage_state()` | Returns what the app keeps for this site or app. |
| `session_state()` | Returns a fingerprint of that, which changes when the session changes. |
| `close()` | Ends the driver. |

- **`Screen`** has `identity`, `title`, `text`, `controls`, an optional `screenshot`, and `details`. `details` holds what
  else a platform can say: texts, items, widgets, errors, dialogs and downloads.
- **`Control`** has `id`, `role`, `name`, `value`, `states`, `bounds`, `attributes` and `children`.
  - `role` uses ARIA's words: button, link, textbox, checkbox, combobox, cell.
  - `states` can include enabled, checked, focused, visible, required and selected.
  - `attributes` holds the platform's extras. A web control keeps the page's whole record in `attributes['dom']`, so
    nothing is lost.
- **`Action`** has a `kind` from one shared vocabulary: click, tap, type, clear, key, select, check, scroll, hover, drag,
  long_press, swipe, back, forward, reload, close_tab, upload, switch_target, open and wait_for. A driver may also name actions of its own in
  `capabilities()`. The web driver also takes the older action names the planner uses (input, select_dropdown, send_keys,
  navigate, go_back, wait, upload_file) for the shared ones.
- **`ActionResult`** says whether the action succeeded. If not, it gives what was refused and why, or the error, plus what
  the action found.

## The safety gate sits above the driver

`Driver.act()` runs `gate()` first, which runs `action_refusal` and the approvals, and only then the platform's `_act()`.
The gate is the same code for every platform.

- It judges each action by its gate name. A tap or a long press is a click, typing is input, and opening a screen is
  navigation.

## What the agents call

The agents call convenience methods built on the contract. A driver only has to implement the contract.

| Method | Built on |
|---|---|
| `read_page()` | `observe().view()` |
| `use_control(control, value, where)` | `act(Action(..., as_the_control_takes=True))` |
| `perform(name, control, value, where)` | `act(Action(name, ...))` |
| `open_url(url)` | `open(url)` |

Some extras have answers that are right for a platform without them, so the agents never ask which platform they are on:

| Extra | Answer on a platform without it |
|---|---|
| `settle`, `load_whole_page`, `show_status` | Do nothing. |
| `control_state`, `response_body`, `read_json` | None. |
| `send_again` | Not sent. |
| `place_refusal` | Nothing refused. |
| `field_problems`, `text_around_fields` | Nothing found. |
| `accessibility_violations`, `focus_walk`, `web_vitals`, `screen_picture`, `broken_images`, `security_surface` | Nothing measured: the specialist records the screen as not covered. |

## The specialists' extras

The specialists (`agents/qa_agents/specialists`) judge what a driver measures, and know nothing of the platform. Each extra
answers in a shape any platform can fill:

| Extra | Answer | Web driver |
|---|---|---|
| `accessibility_violations()` | axe-shaped violations: `{id, impact, tags, nodes: [{target, html}]}` | axe-core from `vendor/axe/axe.min.js` (or `QA_AXE_JS`), never a CDN; its own checks of the same rules without it |
| `focus_walk(stops)` | The order Tab reaches controls, each with whether its focus shows | Real Tab presses; the focus ring compared with and without focus |
| `web_vitals()` | `{lcp, cls, inp, ttfb, weight_kb}` | PerformanceObserver; one Tab press for INP |
| `screen_picture(width, height)` | PNG bytes at that size, dates, ads and the agent's pointer masked | Device metrics override, then a screenshot |
| `broken_images()` | Pictures shown that did not load: `[{src, alt}]` | Finished images with no natural size; lazy ones not yet reached, hidden ones and size-less SVGs left out |
| `security_surface()` | `{headers, cookies, https, html, text, scripts, insecure, link_answers, query_fields}` | The page's answer headers, CDP cookies, same-site scripts; link answers only where the safety gate allows the click |

| `layout_facts()` | `{viewport, too_wide, small_targets, tiny_text, fixed, cut, rows, aligned, blocks, dir, lang, locale, text}` | `drivers/web_layout.py`, at the device size and locale the browser has |

An Android or desktop driver fills the same shapes (an accessibility tree's labels, frame timings, a screenshot, the app's
traffic), and the specialists judge them unchanged. Web-only JavaScript lives in `drivers/web_audit.py`.

## What the web driver does like a person

- **Read-back.** After typing, choosing or uploading, the driver reads the control back. A value that didn't land is tried another way: a click into the field and the text inserted, then key by key; a choice by its option text; a file put straight into the field. What real keys leave in a focused field, like a mask dropping letters, is the site's doing. If nothing lands, the step is `AUTOMATION_FAILED`: it is not used, and nothing after it is learned as the site's behaviour.
- **Mouse and touch.** `hover`, `right_click`, `double_click`, `long_press` and `drag` (press, move in steps, release; an HTML5 drag is handed over by Chrome). An element marked `draggable` counts as a control.
- **Tabs and windows.** A control that opens a tab or a popup window moves the driver there, so its answer is read where it shows. Opening the next page closes them and goes back to the first tab.
- **Downloads.** A downloaded file is checked as a person opening it would: saved, not empty, of the type its name says, readable as that type. A broken one makes the flow not work.
- **Uploads.** With no file given, a small valid file is made of a type the field accepts (`learning_agent/sample_files.py`). A field that names its types also gets a check with a file of another type, which must be refused.
- **Frames and shadow DOM.** Controls inside same-origin iframes and open shadow roots are in the controls tree like any other.
- **Endless lists.** Reading a page scrolls until it stops growing, waiting for what each scroll asked the server for, up to a cap. `scroll_to_end` goes further when a flow needs the end.

## The Playwright web driver

`drivers/web_playwright.py` is the web driver, over Playwright. Every run starts its browser through `drivers/web_start.py`.
It replaced the browser-use driver, now removed (`docs/PLAYWRIGHT-MIGRATION.md`). The checks it shares with any web driver
are in `drivers/web_checks.py`, and the page reader in `drivers/web_read.py`. With no browser named it opens the installed Chrome, else Edge, else the bundled Chromium
in its new headless mode, so pages render as they do for a person. It also drives Firefox and WebKit (Safari's engine). It keeps the same contract and rules: the safety gate judges each
action and each page load first (a route on the browser context aborts a page load the gate refuses), the agent's pointer
moves along cursor.py's path and presses through Playwright's mouse, keyboard and touchscreen (the browser's own input events),
and a control something else lies over is not pressed (`CONTROL_COVERED`). Its controls are read in the shape the browser-use driver gave,
so what the agents learned before the move still matches the controls they see.

One exception: a native `<select>` opens a list drawn outside the page in Firefox and WebKit, which no page input reaches, so a
choice in one uses Playwright's `select_option`, which sends the same input and change events.

`start_playwright_driver(url, gate, browser=..., device=..., locale=..., timezone=...)` makes it a phone or tablet (size, pixel
ratio, touch, mobile user agent) and a visitor from another country (Accept-Language, `navigator.language`, `Intl`, time zone).
The compatibility, mobile web and localization testers (`specialists/reach.py`) use it.

- `keep_session=<file>` loads a saved session when the file is there and writes it back on close, so a login carries over.
- `trace_path=<file>` saves a Playwright trace on close: every action with the page before and after, the network and the
  console. Open it with `python -m playwright show-trace <file>`.
- `cdp_url=http://127.0.0.1:<port>` drives a Chrome the person already has open (started with
  `--remote-debugging-port=<port>`), in a tab of its own, so a page renders exactly as they see it. Only that tab and the
  tabs it opens are guarded and followed; the session it reads, saves or signs out of is the site under test's alone, so
  the person's other sites are never saved with the project or signed out. No trace is kept, as it would record their
  other tabs. Closing the driver closes only its tab, never their browser.

## The API driver

`drivers/api.py` is the contract over HTTP, for the API tester (`qa test-api`, `functional/api_tests.py`):

- **Screens** are the endpoints of the learned API catalog, and of an OpenAPI file given with `--openapi`.
- **Acting** sends one request.
- **Signals** are the answers (`network`) and their timings.
- **The gate** judges each request as a link to its address, so the host must be the same. A DELETE needs the
  project's `allow_delete`, and any write needs forms to be allowed.
- **The session** comes from a browser that ran the learned sign-in (`load_state` takes its cookies), or from the
  headers given with `--header`.

## Readiness per platform

What a platform needs on the machine is checked before any run, in `backend/ntests/health.py`: for the web, a Chrome,
Edge or Chromium (`find_browser`, the places Playwright looks). It is shown, not required, as runs of agents that
need no browser still work. A new platform adds its own check there (an Android SDK and a device, say) and to
`setup.ps1`, never inside an agent.

## Limits for now

- **Knowledge stays web-shaped:** the knowledge layer still keys a control by its tag and attributes. A control from
  another platform is described in those terms by `Control.to_dict()`, with its role mapped to a tag (`TAG_OF_ROLE`).
- **Identity is read like a path:** a screen's identity is treated like a URL path. An Android driver should give
  identities like `app://package/Activity`.
- **Web-only output:** the Playwright exporter writes web tests only, from the knowledge package. It never uses a
  driver.

Tests: `agents/qa_agents/tests/test_fake_driver.py` runs the learner and the functional tester on an in-memory app with
no browser.

### Canvas and vision

A canvas has no parts the agents can read. With `VISION_LLM_BASE_URL` set (its own setting, apart from the text model; the local model started with `start_llm.ps1 -Vision` works), a click on a canvas shows the vision model the canvas and the flow's goal, clicks where it points, and counts only if the page changed. Without it the canvas's middle is clicked and the page gets a coverage gap. No hosted model is used unless its address is set.

### Keyboard only

`--keyboard-only` (qa learn, the learner, the interaction bench) reaches each control with Tab and uses it with Enter, Space, typing or Shift+F10. What the keys can't reach or use, and what only a drag or a press and hold does, is an accessibility finding on that page. A typing field, its label or a frame is only focused, as a click would do. A read-only field is treated as a picker, so it must open on Enter or Space. A key counts as answered when the page changes: its text, including a same-site frame's text, the URL, a request, a new tab, a download, or the control's own checked state. A send button whose form still needs its fields also counts as answered. A finding stays on the page until the page is used with the keyboard again.

### The agent's own pointer

Every driver acts as a person does, through the platform's own input system: on the web, Chrome's Input events (pointer moves, presses, wheel turns and key presses), never `element.click()` or a value set by script, and never the computer's own mouse or keyboard, so a person keeps using theirs during a run. On the web the pointer keeps its place between actions and moves to each control along an eased, slightly curved path. It presses at a point inside the control's box, not always the middle. It turns the wheel to bring the control into view. Before pressing, it checks that the point is the control's own. If something lies over the control, such as a banner, a sticky header or a see-through layer, the pointer closes it the way a person would, when it has a close or accept button. Otherwise the cover is named as the reason ("covered by div#shield"). It is never clicked through, and in a test run it is a failed case. Typing is key by key, and text over 200 characters is pasted. Dates and times are typed part by part, as the field shows them. A choice in a list is made with the arrow keys.

When a run is watched (`--watch`, or a live run in the app), the pointer is drawn in the page as a purple arrow labelled "agent", with a ripple on each press. It lets every event through (`pointer-events: none`) and is hidden from screenshots used for checks. `--pace human` (the default when watched) moves and types at a person's speed. `--pace fast` (the default headless, and in benches) keeps the path but drops the pauses. Other drivers say the same in their contract. The test FakeDriver records the control each action went to.
