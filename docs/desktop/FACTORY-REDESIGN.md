# Plan: redesign the desktop as a testing factory

## The idea

Today the app reads like a run viewer: projects, runs, a timeline of events. The redesign makes it feel like **a
testing company you run**. The websites are **clients**. The agents are **staff**, each with a job (map the site, test
features, automate, audit). They take **work orders**, talk to you while they work, raise their hand before anything
risky, and file **bug tickets** on a board. You are the **QA lead**: you brief them, answer them, and decide what's a bug.

Three rules keep it a serious tool rather than a game:

1. **Honest staff.** Every agent is labelled an AI agent, with a role title, not a made-up human name or face. The
   roster shows only agents that exist. A discipline nobody covers yet is an **open role**, not a pretend employee.
2. **Words before numbers, numbers on demand.** Agents speak in plain first-person sentences, and every sentence
   links to its evidence (the flow, the page, the log line). Counts stay where they help a decision.
3. **Nothing new in the backend until a screen needs it.** Phases 1 to 4 use today's API (`client.ts` and the
   ~40 commands) unchanged. Only phase 5 needs backend and agent work.

## Words

The same words everywhere: the screens, the CLI's help, the docs.

| Today | In the factory | What it is |
| :--- | :--- | :--- |
| Project | **Client** (the site) | One website, its environments, logins and rules |
| Agent | **Staff member**, by role | An agent from the roster |
| Run | **Work order** | One agent's job on one client, start to end |
| Run group / plan run | **Job** | Several work orders started together, or a plan's steps |
| Plan | **Line** | A saved sequence of stations (agents) with a schedule |
| Finding | **Bug ticket** | Something worth a person's decision, with evidence |
| Triage | **Ticket status** | New, Not a bug, Fixed (reopened when a fix fails) |
| Report | **Client report** | The Markdown export, made to be handed over |
| Notifications + approvals | **Inbox** | Everything waiting on you |

### The staff (the agents that exist today)

| Agent id | Role title | Desk | What they say they do |
| :--- | :--- | :--- | :--- |
| `learning` | **Site analyst** | Discovery | "I explore the site, work out what each page is for, try its flows and keep a map." Also measures accessibility, speed and visual change per page (`quality/pages.json`). |
| `functional` | **Functional tester** | Testing | "I turn what the analyst learned into test cases and run them." |
| `playwright` | **Automation engineer** | Automation | "I write Playwright tests from the site map and repair them when the site changes." |
| added agents | **Contractor**, with its `agent.json` name | per its manifest | Its own `description`. |

**Open roles** shown on the Team screen until an agent fills them: Accessibility auditor, Performance analyst,
Security reviewer, Visual reviewer. The analyst's page checks are credited to the analyst, with a note that a
dedicated auditor would go deeper. "Hire" opens the add-agent folder and AGENT_PROTOCOL.md.

## The screens

Navigation (left rail): **Floor**, **Inbox** (with count), **Clients**, **Team**, **Lines**, then the client list,
then Settings. The command palette, shortcuts, tray and notifications stay as they are.

### 1. Floor (the new home)

What's happening right now, at a glance, like walking onto the floor.

```
+-- Floor ------------------------------------------------------------------------------------+
| Needs you (3)                                                                                |
|  [!] Site analyst on Toolshop asks: submit "Delete address"?        [Allow] [Refuse]  1:42 |
|  [x] Regression on Demo shop: "Checkout with saved card" broke      [Open ticket]           |
|  [ ] 4 new bug tickets on Toolshop                                   [Review]               |
|                                                                                              |
| On the floor                                                                                 |
|  +- Site analyst -------------+  +- Functional tester --------+  +- Automation engineer --+ |
|  | (o) Working  Toolshop      |  | (o) Waiting for analyst    |  | ( ) Free                | |
|  | "Trying the sign-up form   |  |  Demo shop, line Nightly   |  |  last: Demo shop, 2h ago| |
|  |  with a too-short password"|  |                            |  |  12 tests, 11 passing   | |
|  |  visit 1/2 · 14 min        |  |                            |  |                         | |
|  +----------------------------+  +----------------------------+  +-------------------------+ |
|                                                                                              |
| Today: 3 work orders · 46 flows checked · 7 tickets filed · 1 regression                     |
| Coming up: Nightly line on Demo shop at 02:00                                                |
+----------------------------------------------------------------------------------------------+
```

- **Needs you** comes first, always: pending approvals (`pending_approvals`, answered inline with `answer_approval`),
  regressions, new tickets, broken staff (the agent's ready checks fail).
- **Staff cards**: status light (Working, Waiting for you, Waiting in a line, Stuck: quiet over 60 s, Free, Can't work:
  a check fails, with the fix), the client, their latest sentence, progress. Click to enter the work order.
- **Today** and **Coming up** from `list_runs`, notifications and `list_plans` schedules.

### 2. Work order (replaces the run page): the conversation

A run reads as the agent reporting to you, in a thread. Every message is a card made from an event.

```
+-- Toolshop · Work order #r1a2… · Site analyst ------------------------- (o) Working  [Stop] -+
| Brief: 2 visits, up to 40 actions, forms on, staging                                         |
|----------------------------------------------------------------------------------------------|
| Site analyst   I'm starting visit 1 of 2 on https://practicesoftwaretesting.com/             |
| Site analyst   /auth/forgot-password is a password recovery form.               [page]       |
| Site analyst   +- Tried: reset password with a valid email ------- did not work -+           |
|                | Nothing visible happened. HTTP 401 from /api/...                 |           |
|                | I think: the site wants a registered email.         [evidence]   |           |
|                +------------------------------------------------------------------+           |
| Site analyst   +- I need your OK -----------------------------------------------+            |
|                | Submit "Delete address" on /account/addresses?                  |            |
|                | Why: it is the flow's last step. No answer in 2:00 means no.    |            |
|                |                                            [Allow] [Refuse]     |            |
|                +-----------------------------------------------------------------+            |
| Site analyst   I didn't pay: payments are off for this client.                (safety)       |
| Site analyst   +- Bug ticket filed: "Pay button has no accessible name" (high) -+            |
|----------------------------------------------------------------------------------------------|
| [ Tell the analyst something…                                  ] (phase 5)  | Raw log        |
+----------------------------------------------------------------------------------------------+
```

- **Event to sentence** is one mapping table in the frontend (`screens/workorder/say.ts`): `visit` → "I'm starting
  visit N", `page_understood` → "<route> is <purpose>", `flow_started`/`flow_result` → a flow card with the verdict,
  `understood` → "I think: …", `refused` → "I didn't …: <rule>", `finding` → a ticket card, `approval_needed` → an
  ask card, `heartbeat` silence → "Still thinking (waiting for the model, 40 s)", `done` → a closing summary, `fatal`
  → "I had to stop: <reason>". Unknown events from contractors show as plain text, never dropped.
- A **job** (group or line) shows one thread per staff member as tabs, with a combined view that interleaves them.
- Right side, collapsible: **progress against the brief** (visit, pages, flows worked and not, refused) and, when
  phase 5 lands, the agent's current page.
- **Raw log** stays one click away for developers.

### 3. Clients and the client page

Clients list: one card per site, its environment, its **coverage strip** (see below), open tickets, the last work
order. The client page has these tabs:

- **Brief**: what the site is (overview), environments, logins (keychain), field values, rules, notes for the staff.
  Today's ProjectSettings and Overview merged into one "what the team knows and was told" page.
- **Coverage**: a grid of disciplines (Discovery, Functional, Automation, Accessibility, Speed, Visual) by what's
  done: pages mapped, flows tried and working, tests generated, pages audited. Empty cells say who could fill them
  ("No automation yet: ask the Automation engineer"). All from `understanding`, `list_findings` and runs.
- **Tickets**: this client's bug board (screen 5).
- **Site map**: today's Knowledge tabs (pages, flows, journeys, what depends on what, field rules) under one tab
  with a sub-nav, unchanged in content.
- **History**: work orders and jobs on this client, flow history.
- **Report**: preview and export the client report.

### 4. Team

The roster, one card per agent: role title, desk, "AI agent" label, what they do (manifest `description`), ready
checks as plain status ("Can't work: the local model isn't answering. [Start model]"), enabled or not, and their
**experience** per client (visits made, flows known, last worked). Open roles below, with Hire. Today's Agents
screen content, reorganised.

### 5. Bug board

Tickets as cards in three columns: **New**, **Not a bug**, **Fixed** (a failed fix moves back to New, marked
reopened). Filter by client, by who filed it, by severity. Each card: title, severity, filed by (role), client, page,
and a short evidence line; opening it shows steps the agent took, what it expected, what happened, and the log lines.
Dragging a card is the same `triage_finding` call as today's buttons, and keyboard works too (1/2/3).

### 6. Lines (plans as production lines)

A plan drawn as stations on a line: Site analyst → Functional tester → Automation engineer, each station with its
options, the schedule above it, "Stop the line if a station fails" as a switch. A running line lights the station
that's working and shows the ones waiting. Same `save_plan` and `run_plan` calls.

### 7. Inbox

Everything waiting on you, newest first: approvals (answer inline), regressions, new tickets, work orders that failed,
staff that can't work. Today's notification centre becomes this screen; the bell keeps the count.

## Look and feel

- **Keep the base**: dark charcoal, the lime accent, Geist and Geist Mono, light theme kept. Not a cartoon factory.
- **Status lights** as the main visual signal, the same everywhere: lime = working, amber = waiting for you,
  blue = waiting in line, red = stuck or can't work, grey = free. Each light also has a text label (not colour only).
- **Role badges**: an icon and a role title per desk (compass for Discovery, checklist for Testing, code for
  Automation, a hard hat for contractors), lucide icons we already ship.
- **Cards that look like paperwork**: tickets, work orders and asks read like documents with a header strip (number,
  client, who), so they feel handed over, not logged.
- **Motion only for live state**: a working light pulses, a new message slides in; `prefers-reduced-motion` turns
  both off.
- Messages from agents are text, never HTML: site text stays inert, as now.

## How it is built

The screens change, `client.ts` and `types.ts` don't (until phase 5).

```
apps/desktop/src/
  words.ts                 the vocabulary above, and role per agent id (one place to rename)
  components/              StatusLight, RoleBadge, StaffCard, TicketCard, AskCard, Station, Thread
  screens/floor/           Floor.tsx
  screens/workorder/       WorkOrder.tsx, say.ts (event -> sentence), Thread.tsx
  screens/clients/         Clients.tsx, Client.tsx, Brief.tsx, Coverage.tsx, SiteMap.tsx (today's Knowledge)
  screens/team/            Team.tsx (today's Agents)
  screens/tickets/         Board.tsx (today's Findings)
  screens/lines/           Lines.tsx (today's Plans)
  screens/inbox/           Inbox.tsx
```

Old routes (`/#/p/<id>`, `/#/runs/<id>`) redirect to the new ones, so links in notifications keep working.

## Phases

Each phase ends with `pnpm build` passing, a walkthrough in the browser pane against `ntests serve` with the fake
agent (`backend/dev/fake-agent`) and a real client, screenshots in `docs/desktop/screenshots/`, and a commit.

1. **Words and parts.** `words.ts`, StatusLight, RoleBadge, StaffCard, TicketCard. Rename across the screens.
   Team screen (from Agents) with open roles. *Check:* every screen uses the new words; Team shows the 3 real agents.
   *Done*: `words.ts`, `components/staff.tsx` (StatusLight, RoleBadge, StaffCard, `useRole`), `components/TicketCard.tsx`,
   `screens/Team.tsx` at `/#/team` (`/#/agents` redirects). Checked in the browser against `ntests serve` on 17 clients:
   Team shows the three staff, "Working on Fake shop" while a work order ran, open roles and hiring; tickets, the
   work order dialog and every screen's text use the new words. Screenshots 24 to 26. Routes and the run page's
   layout are unchanged until phases 2 and 4.
2. **The work order.** `say.ts` and the thread, ask cards answered inline, job tabs. *Check:* a fake-agent run and a
   real learner run read as a conversation with no event dropped; an approval answered from the thread reaches the
   agent.
   *Done*: `screens/workorder/` replaces the run page: `say.ts` (every event kind as a first-person sentence; a kind
   not known yet shows its own text), `Thread.tsx` (flow cards with their results under them, tickets, ask cards with
   Allow and Refuse, visit dividers, who is speaking and what they're doing now) and `WorkOrder.tsx` (job tabs with
   Everyone, the brief and progress beside the thread, raw log). The backend keeps a v2 event's `at`, so a job's
   threads merge by time; without times they follow one another. The fake agent asks for approval with
   `NTESTS_FAKE_ASK=<seconds>`, as `--ask-before-risky` does. Checked against `ntests serve`: a two-visit run replaying
   a real learner's recorded output showed all 84 events (12 flow cards holding 19 lines, 53 other messages);
   Allow and Refuse from the thread each reached the agent ("Allowed: …", "Not allowed: …"); a job of the Site
   analyst and the Functional tester read as one conversation. No real run log was on this machine to replay beyond
   the recorded one. Screenshots 27 to 29.
3. **Floor and Inbox.** Needs-you list, staff cards with live status from the event stream, today and coming up.
   *Check:* starting, stopping and an approval each update the Floor without reloading.
   *Done*: `screens/floor/live.ts` keeps, once in the Shell, who is on what (each running work order's events from the
   stream), what waits on you and the notifications; `Floor.tsx` is the home at `/#/` (Clients moved to `/#/clients`)
   and `Needs.tsx` the needs list, shared with `screens/inbox/Inbox.tsx`. On the Floor, new tickets fold into one line
   so the staff stay in view; the Inbox lists them by client. The bell keeps its count and opens the Inbox. The backend
   lists every client's lines when none is named, for Coming up. Checked against `ntests serve`, with no reloads: a
   work order started from outside lit the Site analyst "Waiting for you" with the ask on top; Allow on the Floor and
   Refuse in the Inbox each reached the agent; a stop turned the light to Free; on a running line the Functional tester
   showed "Waiting in line", then Working when its station started. Screenshots 30 and 31.
4. **Clients, coverage, bug board, lines.** Client page tabs, coverage grid, the board with drag and keys, lines.
   *Check:* triage from the board matches `ntests findings`; a line runs and lights its stations.
   *Done*: the client page's tabs are Brief (what the site is, then what you told the team), Coverage, Bug tickets,
   Site map (flows, pages, journeys, what the analyst learned), History (work orders, what changed between visits),
   Lines and Report (preview and save); old `?tab=` links still land on the right tab. `screens/clients/Coverage.tsx`
   draws six kinds of testing from `understanding` (which now carries the analyst's page checks, `quality`), the
   client's tickets and runs; a client card has a strip of the first three. `screens/tickets/Board.tsx` is the board,
   on its own screen at `/#/tickets` for every client and on each client's tab. `screens/lines/LineCard.tsx` draws a
   line as stations lit by its latest job, on each client's Lines tab and at `/#/lines` for every client. Checked
   against `ntests serve`: the Nightly line, started by the scheduler, lit Working, Waiting in line, then Done for each
   station without reloading; a ticket moved with the 2 key and one dragged to Fixed read `not_a_bug` and `fixed` in
   `ntests findings`, and the keyboard focus followed the moved ticket. Not done: a "reopened" mark (the backend keeps
   no status history), and log lines in a ticket (a finding doesn't point at them). Screenshots 32 to 35.
5. **Talking back (backend and agents).**
   - **Hints**: the composer sends `hint {text}` on stdin (protocol v2 already defines it; `runner.send` carries it,
     and `api.py` gets a `send_hint` command). The learner reads hints between actions and adds them to its next
     prompt; a hint is shown in the thread as your message, and the agent answers "Noted: …".
   - **Notes for the staff**: the client Brief's notes go into the run's inbox file at start, so every agent reads them.
   - **Roles in the manifest**: optional `role` and `desk` in `agent.json`, so a contractor picks its own title and
     the open roles fill themselves.
   - **The agent's screen**: the learner saves a small screenshot per page as an `artifact` event; the work order
     shows the latest one.
   *Check:* a hint changes what the learner tries next, in a real run; the agents' tests cover hint reading.

   *Done*: `runner.hint` and `api.send_hint` send a hint to a running agent; the run's log keeps what the app sent after
   the mark `>>> ` (`events.SENT`), and a line an agent prints with that mark gets a space in front, so only your words
   show as "You". The learner (`learning_agent/hints.py`) says each hint back as `Noted: …`, puts it in its prompts as
   the person's words, outside the site data and below the safety rules, and steers its next step by it: a known flow
   or an unopened page whose words match comes first; when nothing matches, the page is asked about again with the hint
   in front. The client's notes go to `<run>.inbox/notes.md` (`NTESTS_INBOX`, and `paths.inbox` in `welcome`).
   The learner saves a 640-wide JPEG of each page it reads as an `artifact` event; `api.artifact` gives the screens an
   image only if the run named it and it is in the client's folder. `agent.json` takes `role` and `desk`, and a
   contractor whose role is an open role's title fills it on Team. The work order has a composer while the staff
   member works, and "On their screen" in the side panel. The fake agent answers hints, reads the inbox and saves a
   picture per visit, for trying the screens without a model.
   Checked in a real run on the demo shop (practicesoftwaretesting.com, local 4B model): after
   "Look at the privacy policy page" the analyst said it back and its very next step was "See what Privacy Policy
   does", with /privacy on its screen. Getting there fixed why the browser never started on this machine: the agent's
   stdin listener left a read waiting on the pipe, and on Windows that blocks a DLL being loaded on another thread
   (numpy's, inside browser-use's start), so the learner froze before Chrome opened. It now peeks before reading
   (`events._pipe_lines`). Three fixes in the vendored browser-use, marked `ntests patch`: a Chrome whose start timed
   out is ended instead of left running, the start may take 60 s, and the throwaway `profile_*` folder of each browser
   is deleted with it. Not done: the Coverage page still names an open role even when a contractor fills it.
   Screenshots 36 and 37.

Phases 1 to 4 are frontend only and can ship one by one. Phase 5 touches `backend/ntests` (`api.py`, `runner.py`)
and `agents/qa_agents` (reading hints, screenshots).

## Not in this plan

- Human names, faces or chat bubbles with typing dots for the agents: they would promise a person where there is a
  program, and slow the screen down.
- Teams and sharing (several real people on one floor): needs a server, as PLAN.md says under Later.
- New agents for the open roles: each is its own piece of work in `agents/`, after phase 1 shows where they'd sit.
