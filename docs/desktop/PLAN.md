# ntests desktop: plan

ntests lets developers, companies and QA engineers point AI agents at a website they build, watch the agents learn
and test it, and act on what they find. It is a desktop app and a CLI over one Python backend. The agents themselves are
the Python package in `agents/`, which the backend **runs** through its `qa` command line and **reads** through the
knowledge package it exports.

## How it fits together

See [../ARCHITECTURE.md](../ARCHITECTURE.md): the screens, the Python backend, the agents and the contract between them.

## Who it is for, and what they need

| User | Needs |
| :--- | :--- |
| Developer | Point it at localhost or staging, see what broke after a change, rerun quickly, use it from the CLI and CI |
| QA engineer | See every flow the agent tried with evidence, triage findings, export a report, keep test logins safe |
| Company / team lead | Several projects, history per site, a readable report, safe defaults for production |

## Features

Status: **Built** works end to end now. **Next** is planned for the following iterations. **Later** needs backend work first.

### Getting started
- Built: first-run checks: Python found, agent folder found, local model answering; start the local model from the app.
- Built: settings: Python path, agent folder, data folder, model URL, run defaults, theme.
- Next: install check for Chrome and browser-use's browser; one-click fix.

### Projects
- Built: create a project from a URL: name, environment (local, staging, production with a warning), forms allowed or not.
- Built: test login: field keyword plus value kept in the OS keychain, never in files or logs; passed to the agent
  as an environment variable named in `site_profile.json`.
- Built: fixed field values (like a postcode format the site wants).
- Built: project list with what is known: pages understood, flows that work, flows broken, last run.
- Built: edit and delete a project (deleting keeps nothing of the app's records, and asks whether to delete what was learned).
- Next: several environments per project; compare them.

### Agents (more than one kind of testing)
- Built: each agent describes itself in an `agent.json` (id, name, description, version, command with `{python}`,
  `{url}`, `{workspace}`, run options, needs). The site learner is built in; added agents are folders under
  `<data>/agents`. Agents page and `ntests agents [on|off <id>]`: readiness per agent, turn on or off, a broken
  `agent.json` shown with why. A run of the learner refuses to start while it is off.
- Built: agents print JSON lines in one shared format (docs/AGENT_PROTOCOL.md), so the app reads any agent without
  knowing its wording; the learner's text stays readable. A `finding` line shows live on the run page and in the
  CLI, and becomes a project finding (kind "reported") with the same triage, from the latest completed run.
- Built: pick agents in the run dialog, with each one's options drawn from its agent.json; started together they
  form a group, shown as one lane per agent on the run page. One run per agent per project, so others can start
  beside a running one. Findings tagged with the agent that found them, filter by agent; reported findings come from
  each agent's latest completed run. Runs tables show the agent. CLI: `ntests run --agent <id> --set name=value`,
  exit 2 on a high finding. `dev/example-agent` is a stand-in added agent that reaches no site.
- Next: name tasks ("Accessibility", "Regressions") over agents, so the dialog offers what to test, not who.
- Built: test plans, a saved sequence of agents with each step's options, per project. A step starts when the one
  before ends; a failed or stopped step stops the plan unless told to keep going. Plans tab with an editor (add,
  reorder, remove steps), Run now, and a schedule: hourly, daily or weekdays at a time. Schedules run while the app
  (also in the tray) or `ntests serve` is open; a time missed while closed runs once when it opens the same day. The
  run page shows a plan's steps as lanes, later ones waiting. A notification says how the plan went. CLI:
  `ntests plan list|add|run|remove`, `plan run` streams every step with the same exit codes as `run`, for CI and cron.
- Next: a plan's history (each time it ran, how each step went) and comparing two runs of a plan.

### Runs
- Built: start a run: visits, actions per visit, visible or headless browser, forms, screenshots for the model.
- Built: live view: what the agent is doing now, a timeline of pages read, flows tried and their verdicts, what the
  model understood, actions the safety gate refused, journeys; raw output; elapsed time; stop (kills the browser too).
- Built: run history with status, duration, exit reason and full log.
- Built: one run per site at a time (two would share one memory); a warning when two runs use the local model.
- Next: notification when a run ends or a flow breaks that used to work.
- Later: pause and approve risky actions (needs the Python approval flow).

### Understanding (from the site's memory)
- Built: overview: what the site is, main journeys, business rules, open questions, numbers per visit.
- Built: what changed on the last visit: flows that broke (regressions) and flows fixed, from each visit's verdicts.
- Built: pages: route, what it is for, confidence.
- Built: flows: goal, page, normal or negative, verdict, last result, times run; filter and search.
- Built: journeys: steps in order and whether they worked end to end.
- Built: what depends on what: facts each flow needs and produces.
- Built: field rules, test accounts made (emails only), data flow between pages.
- Built: observation log: every flow run with the model's explanation and the rule it shows.
- Built: model use per visit: calls, seconds, tokens, falling with experience.
- Built: the agent's own report (`site_knowledge.md`).

### Findings
- Built: regressions first: a flow that worked on an earlier visit and fails now.
- Built: from evidence: flows that did not work, negative flows the site wrongly accepted, page and request errors,
  failed data checks, journeys that broke, surprises.
- Built: triage: open, not a bug, fixed; kept in app.db across runs.
- Built: export a Markdown report of a project: understanding, findings, history.
- Later: judged findings from a bug-finding agent, screenshots per step.

### Release gate and the specialists (phases 4 and 5)
- Built: a client's Release tab: each build the gate judged (`ntests gate`), Go, Go with risks or No-go, why it stops,
  the risks it would ship with, what nobody checked, every requirement and ticket on the build. Each client card shows
  its latest build's verdict.
- Built: Coverage by question: does it work (discovery, functional, API, automation), is it good to use (accessibility,
  speed, visual, security), does it work everywhere (browsers, phones and tablets, languages), each with its
  specialist's last work order, open tickets and a button that opens the work order dialog with them picked.
- Built: New client asks what to test: Web today; Android, iOS and Desktop app shown as coming later.
- Next: ask the gate for a verdict from the app (needs a `judge_release` command in the backend).

### One app for three kinds of user (redesign)
- Built: "View as" Client, Project manager or Developer in the title bar, remembered. It changes what the app leads
  with (menu order, Home, a client's tabs), never what anyone may do: every screen stays reachable.
- Built: Home per view. Client: each site's release status, its three areas, open bugs by severity, the report.
  Project manager: what waits on you, each test plan's progress, release readiness, the team now, what's scheduled.
  Developer: bugs to fix across clients, work orders, the CI commands for `ntests run` and `ntests gate`.
- Built: a client's Overview tab: the verdict, the three areas, what waits on you here, and the five steps to a release
  with the next one as a button. Settings moved to its own tab. Tabs ordered per view.
- Built: plainer names: Floor is the Live office (Home took its place), Lines are Pipelines, Bug board is Bugs.
- Built: "How ntests works": the words and where each kind of user starts, on first open and from the ? button.

### CLI (same core)
- Built: `ntests doctor`, `ntests project list|add|remove`, `ntests run <project>` (streams the same events),
  `ntests findings <project>`, `ntests report <project> [-o file]`.
- Built: exit code 1 when a run ends with flows broken, so CI can gate on it.
- Built: `--json` output for CI tools, and exit code 3 when a flow that worked before broke.

### What every desktop app needs
Built and type-checked; the parts only the desktop shell can do (single copy, window size, tray, close guard, OS
notifications, save and open dialogs) wait for a Windows build to be tried, as Smart App Control blocks it on this machine.
- Built: command palette (Ctrl+K): jump to any project, run or screen, and run actions by name.
- Built: keyboard shortcuts (Ctrl+N new project, Ctrl+, settings, Ctrl+1..9 projects, ? for the list), Esc closes dialogs.
- Built: theme follows the system, or light or dark by choice.
- Built: notification center: runs that ended, regressions found, runs that failed; unread count; kept across restarts.
- Built: OS notifications when a run ends while the app is in the background.
- Built: only one copy of the app runs; opening it again brings the window forward.
- Built: the window opens where and as large as it was left.
- Built: closing while a run goes on asks whether to stop it or keep it running in the tray.
- Built: tray icon: show the window, see runs going on, quit.
- Built: About: version, data folder, open the data folder, copy diagnostics.
- Built: diagnostics: versions, settings without secrets, readiness, recent runs and their last lines, to attach to a bug report.
- Built: disk use per project and for run logs; delete old run logs.
- Built: export projects to a file a teammate can import (no logins, which stay in each person's keychain).
- Next: scheduled runs while the app is open (nightly, or every few hours), with the same notifications.
- Next: updates: check for a new version and install it (needs a signed release and an update server).
- Next: start with Windows, minimized to the tray, for scheduled runs.
- Later: crash reports sent with consent; usage that never includes site data.

### Testing work
- Built: flow history: each flow's verdict on every visit, to see flaky flows and when something broke.
- Next: compare two runs side by side: pages, flows and verdicts that differ.
- Next: tags and notes on flows, like "known issue" or "skip".

### Later, once the Python side has it
- Generated Playwright tests: view, run, results (Test Studio).
- Scheduled runs and comparing two runs of the same site.
- Approvals for risky actions and pausing on a CAPTCHA.
- Teams: shared projects, a server instead of localhost.

## Words

The app uses the words most testing tools use, so every kind of user reads it the same way:

- **Project**: one website the team tests (was "client").
- **Test run**: one job given to a tester (was "work order").
- **Bug**: something a tester filed, New until you decide (was "bug ticket").
- Pipeline, Live office, Release and Team keep their names.
- "Client" stays only where it means the person whose site it is: the "View as: Client" switch and the client report.

## Safety rules the app keeps
- Forms are off by default; production shows a warning and keeps forms off unless the user turns them on knowingly.
- Secrets live only in the OS keychain and the agent's environment, never in app.db, profiles, logs or reports.
- Page text from sites under test is shown as text, never as HTML.
- The app never edits the agent's memory; it only reads it.

## Build order
1. Core: data folder, app.db, projects, health. CLI `doctor` and `project`.
2. Runner and event parsing; CLI `run`; live view in the app.
3. Knowledge reader and the Understanding screens.
4. Findings, triage, report export.
5. Settings, keychain logins, polish, end-to-end check as a user on a real site.

## Mascot and brand

The logo is the ntests mascot, a test tube in goggles and a lab coat; each agent is the same character in its own colour, holding the tool of its trade (`src/components/Mascot.tsx`). The main mascot's teal is the app's one brand colour. The app, tray and window icons in `backend/ntests/assets` and `public/ntests.svg` are drawn from it: with `pnpm dev` running, `gallery.html?icon=256` shows one at a given size.
