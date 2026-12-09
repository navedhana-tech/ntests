# Drivers

A driver is one platform behind one contract. The learner, the functional tester and the judge only talk to a `Driver`
(`agents/qa_agents/drivers/base.py`). Everything platform-specific, such as the DOM, CDP and browser-use, lives in the
driver (`drivers/web.py` for the web).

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
  long_press, swipe, back, upload, switch_target, open and wait_for. A driver may also name actions of its own in
  `capabilities()`. The web driver offers every browser-use action this way.
- **`ActionResult`** says whether the action succeeded. If not, it gives what was refused and why, or the error, plus what
  the action found.

## The safety gate sits above the driver

`Driver.act()` runs `gate()` first, which runs `action_refusal` and the approvals, and only then the platform's `_act()`.
The gate is the same code for every platform.

- It judges each action by its gate name. A tap or a long press is a click, typing is input, and opening a screen is
  navigation.
- The web driver runs the same `action_refusal` inline on browser-use's own parameters, as it always has. It does this in
  `_perform` and `_own_action`.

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

## The API driver

`drivers/api.py` is the contract over HTTP, for the API tester (`qa test-api`, `functional/api_tests.py`):

- **Screens** are the endpoints of the learned API catalog, and of an OpenAPI file given with `--openapi`.
- **Acting** sends one request.
- **Signals** are the answers (`network`) and their timings.
- **The gate** judges each request as a link to its address, so the host must be the same. A DELETE needs the
  project's `allow_delete`, and any write needs forms to be allowed.
- **The session** comes from a browser that ran the learned sign-in (`load_state` takes its cookies), or from the
  headers given with `--header`.

## Limits for now

- **Knowledge stays web-shaped:** the knowledge layer still keys a control by its tag and attributes. A control from
  another platform is described in those terms by `Control.to_dict()`, with its role mapped to a tag (`TAG_OF_ROLE`).
- **Identity is read like a path:** a screen's identity is treated like a URL path. An Android driver should give
  identities like `app://package/Activity`.
- **Web-only output:** the Playwright exporter writes web tests only, from the knowledge package. It never uses a
  driver.

Tests: `agents/qa_agents/tests/test_fake_driver.py` runs the learner and the functional tester on an in-memory app with
no browser.
