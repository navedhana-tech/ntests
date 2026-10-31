# Desktop App Design: Testing Agent Control Center

Status: proposal for review. Date: 2026-10-31. Backend baseline: commit `77d960b`.

**Who builds what.** You build the desktop app (sections 4, 5, 6). I build the backend (sections 7, 8, 9, 13). Section 8 is the contract between us. If you need a change, change section 8 first, so both sides stay in step.

---

## 1. Goal and scope

The app is one place to:

1. Manage **projects**: the sites under test, their environments, logins and safety rules.
2. Start, watch, pause, stop and compare **agent jobs**: exploration, test generation, manual test plans, site analysis and test execution.
3. Control **browsers**: saved logins, profiles, visible or headless runs, stepping in when a human is needed.
4. Review **results**: site map, elements and locators, evidence of bugs, generated tests.

**First version is for:** one person, one Windows machine, running a local LLM or a hosted one.

**Not in the first version:** user accounts, teams, cloud sync, remote workers, a plugin system, mobile testing. Nothing below blocks adding them later.

### Decisions at a glance

| Decision | Choice | Why |
| :--- | :--- | :--- |
| Desktop shell | **Electron + React + TypeScript + Vite** | Generated tests are Playwright TypeScript, so Node is needed anyway. One language across the UI and shell. |
| Backend process | **One local Python service** started by the app | The agents are Python. The UI never imports or runs agent code. |
| UI to backend | **REST for commands, one WebSocket for live events** | Simple to debug. FastAPI generates the OpenAPI contract and your TypeScript types. |
| Agent isolation | **One Python worker process per job** | A browser crash, a CDP stall or a hung LLM call can't take down the app or other jobs. |
| Live browser view | **Step screenshots, plus a real visible browser window for takeover** | Screenshots are already captured. Streaming video and forwarding input to an embedded view can wait. |
| Default safety | **Risky actions stay blocked. Approval is opt-in, per project.** | Keeps today's guarantee. The UI can't weaken it by accident. |

Tauri is the reasonable alternative to Electron: smaller installs, but it adds Rust and you would still ship Node to run Playwright. Choose it only if install size matters more to you than a single language.

---

## 2. What exists today, and what the app needs

The UI plan depends on these findings from the current code.

### Already usable

| Capability | Where |
| :--- | :--- |
| Run exploration in `fast`, `hybrid` or `llm` mode | `PersistentExplorationAgent.run()`, `exploration/adapter.py` |
| Per-step hooks | `on_step_start`, `on_step_end` passed to `Agent.run()` |
| Pause, resume, stop | `Agent.pause()`, `resume()`, `stop()`, `agent/service.py:3867` |
| Knowledge queries | `WebsiteKnowledgeStore`: `export_observation_dataset`, `list_logical_elements`, `get_ranked_locators`, `get_reliability_report`, and others |
| Downstream agents | `AutomationTestDevelopmentAgent`, `ManualTestingAgent`, `WebsiteAnalyzerAgent`, `FunctionalBugAgent`, each in its own folder under `agents/` |
| Compilation and execution records | `test_compilations`, `execution_attempts` tables |
| Save and load login state | `BrowserSession.export_storage_state()`, `BrowserProfile.storage_state` |
| Browser events | `event_bus` with `TabCreatedEvent`, `DownloadStartedEvent`, `TargetCrashedEvent`, `DialogOpenedEvent`, and others |
| Attach to a running browser | `BrowserProfile.cdp_url` |
| Site rules | `SiteProfile`: field values, credentials as env var names, allowed action patterns |
| Answer-key test site | `exploration/tests/benchmark_site.py`, which you can also use for UI end-to-end tests |

### Gaps the backend must close first

| # | Gap | Effect on the app | Evidence |
| :--- | :--- | :--- | :--- |
| G1 | No service API. Setup lives inside the CLI's `main()`. | Nothing for the app to call. | `run_exploration.py:218` |
| G2 | Consequential actions can only be blocked. `require_confirmation_for_consequential` is defined but never read. | No approval flow exists. | `exploration/views.py:47` |
| G3 | "Pause on challenge" actually **stops** the run. | A CAPTCHA ends the job, so the user can't solve it and continue. | `exploration/adapter.py:796` |
| G4 | All runs share one browser profile folder, and startup deletes its lock files. | Two jobs at once could corrupt each other. | `run_exploration.py:63`, `:274` |
| G5 | `Agent.pause()` and `resume()` print to stdout, and the inner agent is private (`_agent`). | The worker needs a public control method and can't use stdout for its protocol. | `agent/service.py:3869`, `exploration/adapter.py:194` |
| G6 | Steps aren't emitted as events. | No live monitor. | Only logs and instrumentation counters today |
| G7 | No concept of a project, job or browser profile. | Nothing to group work under. | The schema stops at `websites` and `exploration_runs` |
| G8 | Generated tests have never been run in Playwright. | The Test Studio's Run button has no proven path behind it. | Known limitation |
| G9 | No bug-finding agent. Raw evidence exists (errors, contradicted outcomes), not findings. | The Findings screen starts as an evidence list. | Only `WebsiteAnalyzerAgent.audit_website()` exists |
| G10 | Exploration has not been re-run on a real site since the recent fixes. Older stored data is unreliable. | UI built on benchmark data could meet surprises. | Benchmark 97.5% is local only |

Screens that depend on a gap are marked in section 6.

---

## 3. Architecture

```
+---------------------------------------------------------------+
| Electron app                                                  |
|                                                               |
|  Main process                    Renderer (React)             |
|  - starts and stops the service  - screens, no Node access    |
|  - stores secrets (safeStorage)  - REST + WebSocket client    |
|  - native dialogs, tray, alerts                               |
|           | preload bridge: connection info + a few commands  |
+-----------+---------------------------------------------------+
            | spawns                  | HTTP + WS on 127.0.0.1
            v                         v
+---------------------------------------------------------------+
| Control service (Python, one process)                         |
|  REST API | event hub | job queue | approvals | query layer   |
|  Only writer of app.db                                        |
+---------+---------------------------------------+-------------+
          | spawns one per job, JSON lines         | reads
          v over a dedicated pipe                  v
+-------------------------+              +----------------------+
| Job worker (Python)     |  writes      | Data folder          |
| Exploration or another  |------------->| app.db               |
| agent + BrowserSession  |              | knowledge/           |
+-----------+-------------+              |   knowledge.db       |
            | CDP                        |   snapshots          |
            v                            | profiles/ jobs/      |
+-------------------------+              +----------------------+
| Chrome (one per job)    |
+-------------------------+
```

Rules that keep this simple:

- **The renderer talks only to the service.** It never touches SQLite, files or Chrome directly.
- **Two databases.** `app.db` is what the app manages. `knowledge.db` is what agents learned and keeps its current schema. Links between them are plain IDs.
- **The worker owns the browser.** Every browser action goes through the job's worker, so a user action can't race the agent.
- **Events are saved first, then sent.** If the UI restarts, it reloads what it missed, so the monitor is never a separate version of the truth.

### Starting up

1. Electron starts the service with a random port and a random token passed through a private channel, not the command line.
2. The service prints a ready line. Electron passes the port and token to the renderer through the preload bridge.
3. The renderer calls `GET /v1/health` and shows a clear error screen if the service doesn't start, with its log file.

### Shutting down

If jobs are running, ask: **Keep running in background** (tray icon, service stays alive) or **Stop jobs and quit**. On the next start, any job whose worker is gone is marked `interrupted`. Its knowledge is safe, because exploration persists each step as it goes.

---

## 4. Frontend structure

**Suggested libraries.** These are recommendations, so replace any you don't like:

| Need | Choice |
| :--- | :--- |
| Server data and caching | TanStack Query |
| Routing | React Router |
| Components | shadcn/ui on Radix (accessible defaults), Tailwind |
| Large tables | TanStack Table + TanStack Virtual |
| Site map graph | React Flow with ELK layout |
| Code and diffs | Monaco, loaded only on the Test Studio screen |
| API types | `openapi-typescript`, generated from `/openapi.json` |
| UI tests | Playwright in Electron mode |

Skip a global state library at first. Server data goes in TanStack Query, and local UI state stays in components.

**Suggested folders:**

```
app/
  electron/     main.ts, preload.ts, service-process.ts
  src/
    api/        generated.ts, client.ts, events.ts
    screens/    projects/ monitor/ approvals/ sitemap/ elements/
                findings/ tests/ browsers/ settings/
    components/ shared UI only
```

**Live data pattern.** On a WebSocket event, update the query cache for that job. On reconnect, send the last `seq` you saw, and the service replays what you missed. If you fall too far behind, refetch from REST.

**Electron security, required from day one:** `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, a strict Content Security Policy, and `shell.openExternal` only for `http` and `https` URLs. Page titles, element labels and errors come from **websites under test**, so treat them as untrusted. Render them as text, never as HTML.

---

## 5. Navigation and core model

```
Sidebar (global)            Project sidebar (inside a project)
- Projects                  - Overview
- Activity (all jobs)       - Runs
- Approvals (badge)         - Site map
- Browsers                  - Elements
- Settings                  - Findings
                            - Tests
                            - Project settings
```

```
Project
 +-- Environment (dev, staging, production; has one origin + allowed hosts)
 |    +-- maps to one `websites` row in knowledge.db
 +-- Site rules (SiteProfile)
 +-- Credential sets (references to stored secrets)
 +-- Browser profiles
 +-- Jobs
      +-- type: explore | generate_tests | manual_plan | analyze | run_tests
      +-- Events, Approvals, Artifacts
```

A **job** is the one thing the app monitors, whatever the agent. A new agent type then needs no new monitoring screen, only its own results view.

### Job states

```
queued -> starting -> running <-> paused
                        |  ^
                        v  |
                   waiting_human
                        |
          stopping -> completed | interrupted | failed | cancelled
```

| State | UI shows | Actions |
| :--- | :--- | :--- |
| `queued` | Position in queue | Cancel |
| `starting` | "Opening browser" | Cancel |
| `running` | Live monitor | Pause, Stop |
| `paused` | User paused it | Resume, Stop, Open browser |
| `waiting_human` | **Why**: `approval` or `challenge` | Approve/Deny, or "I finished, continue" |
| `stopping` | Finishing the current step | Force stop (after 15 seconds) |
| `completed` | Result and `stop_reason` | Re-run, View results |
| `interrupted` | What stopped it. Data so far is kept. | Re-run |
| `failed` | Error message and worker log | Re-run, Open log |

**`completed` doesn't mean the site was fully covered.** It can mean the step budget ran out, so always show `stop_reason`.

---

## 6. Screens

Availability: **Ready** = the backend data exists and only needs an API. **Needs G#** = depends on the gap in section 2.

### 6.1 Projects (Needs G7)

Card or table: name, environments, last run, status, counts of states and open findings. Actions: new project, import, delete.

**New project wizard:** name and URL, then environment type, allowed hosts, login (none, or capture now, see 6.8), then a first run.

If the user selects **production**, show a clear warning and turn off `allowed_action_patterns`, which the safety gate ignores in production anyway.

### 6.2 Project overview (Ready after G7)

Last run result, states and transitions over time, locator reliability (`get_reliability_report`), recent findings, jobs waiting on the user.

**Don't show a "coverage %" for real sites.** The 97.5% figure needs the benchmark's answer key, and a real site has none. Show counts and what is left: states found, actions tried, actions deferred, links not yet visited, and why the run stopped.

### 6.3 Run launcher

Fields, each mapping to an existing option:

| Field | Backend option | Default |
| :--- | :--- | :--- |
| Environment | `environment`, `authorized_hostnames` | Project's last used |
| Mode | `exploration_mode` | `fast` |
| Max steps, max states | `max_steps`, `max_states` | 25, 30 |
| Focus area | `target_section` | Empty |
| Browser profile | Profile ID | Project default |
| Visible browser | `headless` | Visible if login might be needed |
| Allow forms | `allow_credentials`, `defer_ambiguous_submissions` | Off |
| Risky actions | **New:** `block` or `ask` | `block` |
| Advanced | `vision_mode`, `enable_precommit`, replay, record network log | Collapsed |

Explain modes in plain words and with expected speed. On the local LLM a single call took about 24 seconds, while fast mode finished the benchmark in about a minute. Warn that hybrid with a tight step budget can spend most of its time waiting on the LLM.

Validate before start: LLM reachable if the mode needs it, URL valid, host in the allowed list. The run should fail in the launcher, not 30 seconds later.

### 6.4 Live run monitor (Needs G5, G6). The main screen

```
+-------------------------------------------------------------------+
| Shop / staging  Explore #41    RUNNING  12/25 steps  01:42        |
|                              [Pause] [Stop] [Open browser]        |
+----------------------------------+--------------------------------+
| Current page                     | Step timeline                  |
| /catalog?page=2                  |  12 click "Next page"     OK   |
|                                  |  11 input "Your name"     OK   |
| +------------------------------+ |  10 click "Add to cart"   ??   |
| |                              | |   9 click "Delete acct" BLOCK  |
| |       latest screenshot      | |   8 navigate /about       OK   |
| |                              | |                                |
| +------------------------------+ | Selected step                  |
|                                  |  Why: new link, nav priority   |
| Now: waiting for LLM (18s)       |  Source: deterministic         |
|                                  |  Expected: page changes        |
| States 14  Transitions 22        |  Observed: URL changed         |
| Blocked 3  Failed 1  Errors 4    |  Outcome: outcome_supported    |
+----------------------------------+--------------------------------+
| Tabs: Timeline | Errors | Network | Downloads | Log               |
+-------------------------------------------------------------------+
```

Design notes:

- **Always show what it is doing right now**, with a timer: planning, waiting for LLM, acting, checking result. A 24-second LLM wait must not look like a hang.
- **Show why, not only what.** The timeline uses `rationale`, `decision_source`, `risk_level` and `outcome`. This is what makes the agent trustworthy.
- **Outcome labels** must separate these, using `ValidationOutcome`:
  - `outcome_supported`: verified
  - `state_changed`: something changed, not proven correct
  - `executed_unverified`: ran, no evidence
  - `outcome_contradicted`: possible bug, highlight it
  - `execution_failed`: the action failed
  - blocked: the safety gate refused it (not an error)
- Virtualize the timeline. Keep auto-scroll, but stop it when the user scrolls up.

### 6.5 Approvals inbox and dialog (Needs G2, G3)

**Approval card:** action, element label, page URL, screenshot, risk reason, time left. Buttons: **Deny** (default, focused) and **Allow once**. There is deliberately no "Always allow" button. Permanent rules belong in project settings, where they are visible.

If nobody answers before the timeout, the action is denied and the run continues.

**Challenge card (CAPTCHA, bot check):** "This site is asking for a human." Buttons: **Open browser** and **I finished, continue**. Agents never solve challenges. If the job is headless, offer **Stop**, because a person can't reach that browser. The launcher should recommend visible mode for sites known to challenge.

Raise a native desktop notification for both, since the user may be elsewhere.

### 6.6 Site map (Ready)

Graph of canonical states and verified transitions, from the observation dataset.

- Node: page title, route, screenshot on hover, error badge.
- Edge: action label, color by validation status.
- Group by route template, because a 500-state flat graph is unreadable. Expand on click.
- Filter by run, status, has errors, and route.
- Node panel: elements, forms, errors, snapshot, incoming and outgoing transitions.
- Offer a table view alongside the graph, which is often the more useful one.

### 6.7 Elements and locators (Ready)

Table from `list_logical_elements`: label, role, pages seen on, best locator, validation status. The detail panel shows ranked locators (`get_ranked_locators`), validation history, and observations. Highlight elements with only a fragile locator (xpath), since they make for fragile tests.

### 6.8 Browsers (Needs G4, G7)

**Profiles list:** name, project, last used, login status, in use by which job.

**Capture login flow:**

1. User clicks **Log in manually**. A visible browser opens with the profile.
2. User logs in, then clicks **Save login**.
3. Backend saves it with `export_storage_state`. No password is ever seen by the app or an agent.

Other actions: open profile in a browser, clear login, duplicate, delete.

**Running browsers panel:** each open browser, its job, its current URL, and **Bring to front** and **Close**. Closing a browser used by a running job asks first and stops the job.

Saved logins are secrets. Show when one was captured and offer a clear button. Never display their contents.

### 6.9 Findings (Partly ready, full version needs G9)

Start as an **evidence list**, labeled that way: JavaScript errors, failed requests, contradicted outcomes, failed downloads, crashes, each with page, step and snapshot. Group duplicates by message and route. Actions: mark as not a bug, export. A real bug-finding agent can then add judged findings to the same screen later.

### 6.10 Test Studio (Generation ready, running needs G8)

Three columns: workflows from `analyze_workflow`, the test specification (steps, assertions, human review items), and the compiled Playwright code in read-only Monaco.

Show blocked items clearly: `DestructiveActionReview` entries and any step that requires human approval. Keep the existing rule that scripts come only from validated specifications.

Results come from `execution_attempts`: pass or fail per test, trace, video, and a link back to the site map state.

Add a Manual Plans tab for `ManualTestingAgent.generate_test_plan()`, with Markdown and CSV export.

### 6.11 Activity

All jobs across projects, with filters, the queue, and a concurrency limit. Compare two runs of the same site: new states, disappeared states, changed elements. Comparison is a backend addition and can come later.

### 6.12 Settings

LLM endpoints (URL, model, key, **Test connection**), data folder and disk use, retention, concurrency limit (default 2), theme, service log, and **Export diagnostics**, which must strip secrets.

### Every screen needs

Empty state with a next step, loading skeleton, error state with retry, and a banner for "backend disconnected, reconnecting". Support keyboard navigation and don't signal status by color alone: BLOCK, OK and FAIL need icons or text as well.

---

## 7. Backend design

**New package `service/`:**

```
service/
  app.py        FastAPI app and routes
  db.py         app.db schema and migrations
  jobs.py       queue, worker spawn, state machine
  hub.py        event save + WebSocket fan-out
  worker.py     job process entry point
  builders.py   builds agents and sessions (moved out of run_exploration.py)
```

`run_exploration.py` then becomes a thin CLI over `builders.py`, so the CLI and app run the same code path.

**New dependencies:** `fastapi`, `uvicorn`. `websockets` is already pinned.

### Worker protocol

JSON lines over a **dedicated pipe, not stdout**, because the agent code prints to stdout (G5). Stdout and stderr go to the job's log file.

```
service -> worker: {"cmd":"pause"} {"cmd":"resume"} {"cmd":"stop"}
                   {"cmd":"approval_result","id":"...","allow":false}
worker -> service: {"event":"step.completed", ...}
```

Force stop: after 15 seconds kill the whole process tree, including Chrome. On Windows that means `taskkill /T /F`.

### app.db tables

| Table | Key fields |
| :--- | :--- |
| `projects` | id, name, created_at, archived_at |
| `environments` | id, project_id, name, kind, origin, allowed_hosts, website_id |
| `site_rules` | environment_id, field_values, allowed_action_patterns |
| `credential_refs` | id, project_id, keyword, secret_name (never the value) |
| `browser_profiles` | id, project_id, name, folder, login_captured_at |
| `jobs` | id, project_id, environment_id, type, status, waiting_reason, config, stop_reason, error, exploration_run_id, created/started/ended |
| `job_events` | seq (auto), job_id, type, ts, payload |
| `approvals` | id, job_id, step, action, label, url, reason, status, decided_by, expires_at |
| `artifacts` | id, job_id, kind, path, size |
| `settings` | key, value |

Use WAL mode, and migrate with the same `schema_version` pattern as `knowledge/db.py`.

### Data folder

Stays under `BROWSER_USE_DATA_DIR`:

```
app.db
knowledge/      knowledge.db, snapshots (existing layout)
profiles/<id>/  browser user data + storage_state.json
jobs/<id>/      worker.log, screenshots/, har/, downloads/, traces/, exports/
```

### Concurrency

- Each job gets its own browser profile folder, or a temporary copy if the shared profile is in use. Lock files are removed only for a profile no job is using (fixes G4).
- A profile can be used by one job at a time. Others stay queued.
- Default limit is 2 jobs. Local LLM jobs run one at a time, since llama-server would slow them all down.
- Several workers writing to `knowledge.db` hasn't been load-tested. WAL and the 5-second busy timeout are in place, but I will test this before relying on it.

### Approval flow (fixes G2, G3)

1. The safety gate sees a consequential action. With policy `block`, nothing changes from today.
2. With policy `ask`, the worker emits `approval.requested` and waits. The job shows `waiting_human`.
3. The user answers, or the timeout denies it.
4. An approval allows **only that action**, is recorded, and never overrides the host allowlist, the forbidden-action rules or the pre-commit network blocking.

Challenges use the same wait, replacing `ag.state.stopped = True` with a pause that resumes on the user's word.

---

## 8. API contract

Base: `http://127.0.0.1:<port>/v1`. Every request needs `Authorization: Bearer <token>`. Full schema at `/openapi.json`.

**Errors, always:**

```json
{ "error": { "code": "profile_in_use", "message": "Profile is used by job 41", "details": {} } }
```

**Lists, always:** `?limit=50&cursor=...`, returning `{ "items": [], "next_cursor": null }`.

### Commands and queries

| Method and path | Purpose |
| :--- | :--- |
| `GET /health` | Version, schema version, LLM reachable, Chrome found |
| `GET/POST /projects`, `GET/PATCH/DELETE /projects/{id}` | Projects |
| `GET/POST /projects/{id}/environments`, `PATCH/DELETE /environments/{id}` | Environments and rules |
| `GET/POST /projects/{id}/credentials`, `DELETE /credentials/{id}` | Credential references, never values |
| `GET/POST /projects/{id}/browser-profiles` | Browser profiles |
| `POST /browser-profiles/{id}/login-session` | Open a visible browser for login |
| `POST /browser-profiles/{id}/login-session/save` | Save the login |
| `DELETE /browser-profiles/{id}/login` | Clear the login |
| `GET /browsers` | Running browsers |
| `POST /browsers/{id}/focus`, `POST /browsers/{id}/close` | Control a running browser |
| `POST /jobs/validate` | Launcher checks, without starting |
| `POST /jobs`, `GET /jobs?project_id=&status=&type=`, `GET /jobs/{id}` | Jobs |
| `POST /jobs/{id}/pause`, `/resume`, `/stop`, `/force-stop`, `/continue` | Control |
| `GET /jobs/{id}/events?after_seq=` | Event history |
| `GET /jobs/{id}/log`, `GET /jobs/{id}/artifacts`, `GET /artifacts/{id}/file` | Logs and files |
| `GET /approvals?status=pending`, `POST /approvals/{id}/decide` | Approvals |
| `GET /environments/{id}/sitemap?run_id=` | States and transitions |
| `GET /environments/{id}/elements`, `GET /elements/{id}` | Elements and ranked locators |
| `GET /states/{id}`, `GET /states/{id}/snapshot` | Page state and evidence |
| `GET /environments/{id}/evidence` | Findings evidence |
| `GET /environments/{id}/reliability` | Reliability report |
| `GET /environments/{id}/workflows`, `GET /test-specs/{id}`, `GET /compilations/{id}` | Test Studio |
| `GET /environments/{id}/export?format=json\|markdown` | Dataset or report |
| `GET/PATCH /settings`, `POST /settings/test-llm` | Settings |

Other agent types start through `POST /jobs` as well:

```json
{
  "project_id": "p1",
  "environment_id": "e1",
  "type": "explore",
  "browser_profile_id": "b1",
  "config": {
    "mode": "fast",
    "max_steps": 25,
    "max_states": 30,
    "headless": false,
    "allow_forms": false,
    "risky_actions": "block",
    "target_section": null
  }
}
```

### Live events

`WS /v1/events?token=...&after_seq=1234`

```json
{ "seq": 1235, "job_id": "j41", "type": "step.completed", "ts": "2026-10-31T10:15:02Z", "payload": {} }
```

Treat `seq` as the only ordering key, and ignore event types you don't recognize, so backend additions don't break the UI.

| Type | Payload |
| :--- | :--- |
| `job.status` | `status`, `waiting_reason`, `stop_reason`, `error` |
| `step.started` | `step`, `url`, `activity` |
| `step.activity` | `activity`: `planning`, `llm`, `acting`, `validating` |
| `step.completed` | See example below |
| `action.blocked` | `step`, `label`, `url`, `reason` |
| `state.discovered` | `state_id`, `url`, `title`, `is_new` |
| `evidence.added` | `kind`, `text`, `url`, `step` |
| `browser.event` | `kind`: `tab_opened`, `tab_closed`, `download`, `crash`, `dialog`, with details |
| `approval.requested`, `approval.resolved` | The approval record |
| `metrics.updated` | Counts for the monitor |
| `artifact.added` | Artifact record |

```json
{
  "step": 12,
  "action_type": "click",
  "label": "Next page",
  "url_before": "http://site/catalog",
  "url_after": "http://site/catalog?page=2",
  "decision_source": "deterministic",
  "rationale": "Next page link",
  "risk_level": "safe",
  "expected_effect": "page changes",
  "observed_effect": "URL changed",
  "outcome": "outcome_supported",
  "duration_ms": 840,
  "source_state_id": "s1",
  "target_state_id": "s2",
  "screenshot_artifact_id": "a77"
}
```

Screenshots travel as artifact IDs, never inside events, so the socket stays fast.

### Building before the backend is ready

Write a small mock server from this section with Node or `json-server`, plus a script that replays a recorded list of events on a timer. When the service's first version lands, I will add a real recorded run from the benchmark site, so you can replay real data. Then swapping mock for real only changes the port.

---

## 9. Security

| Risk | Control |
| :--- | :--- |
| Another local program or web page calls the API | Bind only to `127.0.0.1`, random token, reject unknown `Origin` and `Host` headers |
| Secrets exposed | The value lives in the OS keychain through Electron `safeStorage`, and is passed to the worker as an environment variable, which `SiteProfile.credentials` already expects. Never stored in `app.db`, events or logs. |
| Saved logins stolen | `storage_state.json` stays in the private profile folder and is excluded from exports and diagnostics |
| Website content attacks the UI | Render as text. No `dangerouslySetInnerHTML`. CSP. Sanitize any Markdown report. |
| Website content attacks the LLM | Page text is data for the planner, and the safety gate runs **after** the LLM's choice, so a tricked LLM still can't act outside the rules |
| File path tricks | Artifacts are served by ID only, never by a path from the client |
| Accidental harm in production | Warning and `block` policy by default, and exploration of production stays an explicit choice |

---

## 10. Packaging

- **App:** `electron-builder`, producing a Windows NSIS installer. Unsigned installers trigger SmartScreen warnings, so plan for code signing before giving it to others.
- **Service:** bundle with PyInstaller as a folder, placed in the app's `resources`. During development Electron runs `python -m browser_use.service.app`.
- **Chrome and Playwright:** check on first run, and offer to install what's missing. `GET /health` reports it.
- **LLM:** not bundled. Settings points to your endpoint. Fast mode needs no LLM.
- **Updates:** manual at first. On startup, the service runs migrations and backs up the databases first. If `app.db` is newer than the app, refuse to start, rather than damage it.

---

## 11. Build order for the app

| Stage | You build | Done when |
| :--- | :--- | :--- |
| 1 | Electron shell, service start/stop, mock server, generated types | App opens and shows `/health` |
| 2 | Projects, environments, Run launcher | Can create a project and start a mock job |
| 3 | **Live run monitor** and Activity | Replayed events look right, including reconnect |
| 4 | Approvals and notifications | Approve, deny and timeout work against the mock |
| 5 | Browsers and Capture login | A real login saved and reused in a run |
| 6 | Site map, Elements, Findings | Real benchmark data displayed |
| 7 | Test Studio and Settings | Generated test viewed and run |
| 8 | Packaging | Installer works on a clean Windows machine |

Stage 3 is the highest value and the riskiest, so don't leave it late.

**Testing the UI:** Playwright in Electron mode against the mock server for each screen, plus one end-to-end test that runs a real job on `benchmark_site.py`, which also gives you known expected results.

---

## 12. Things likely to go wrong

| Risk | What to do |
| :--- | :--- |
| Thousands of events slow the monitor | Virtualize lists, batch UI updates, and let older steps load on demand |
| Site map too large to read | Group by route, and keep the table view |
| Orphaned Chrome processes after a crash | Service tracks process IDs and cleans up on start |
| Users trust a green "completed" | Always show the stop reason and unverified counts |
| Disk fills with screenshots | Show usage per job in Settings, with a retention setting |
| Local LLM is slow | Default to fast mode, and show LLM waits openly |
| API changes under you | Section 8 is versioned under `/v1`. Additions don't break you, and I will flag any breaking change here first. |

---

## 13. Backend roadmap

| # | Work | Unlocks for you |
| :--- | :--- | :--- |
| B0 | Real-site validation on SauceDemo, crash handling, concurrent write test, flaky test fix | Confidence that the data is right (G10) |
| B1 | `service/` skeleton: health, projects, environments, settings, `builders.py` | Stages 1, 2 on the real API (G1, G7) |
| B2 | Job worker, control commands, event stream, recorded replay file | Stage 3 (G5, G6) |
| B3 | Per-job profiles, login capture, running browsers | Stage 5 (G4) |
| B4 | Approvals, true pause on challenge | Stage 4 (G2, G3) |
| B5 | Knowledge read APIs: site map, elements, evidence, reliability | Stage 6 |
| B6 | Multi-run memory and run comparison | Run comparison in Activity |
| B7 | Run generated tests in Playwright, wire up results | Stage 7 (G8) |
| B8 | Bug-finding agent, scheduled runs | Full Findings screen (G9) |
| B9 | Packaged service, diagnostics, retention | Stage 8 |

---

## 14. Questions for your review

These have defaults, so nothing is blocked. Tell me only if you disagree.

1. **Electron rather than Tauri.** Default: Electron.
2. **One user and one machine for the first version.** Default: yes. Teams would mean moving the service off localhost and adding real accounts.
3. **No embedded browser view at first.** Default: screenshots plus a real browser window.
4. **Risky actions blocked by default, approval opt-in.** Default: yes.
