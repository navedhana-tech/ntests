# Agent protocol, version 2 (design)

Status: **being built**. Done: the envelope, `hello`, `welcome`, `heartbeat`, `cancel`, the `protocol` range in
`agent.json`, and the learner printing events only (step 1 of "Order of work"); `ask`/`answer` through the approvals
folder; `hint` on stdin, the inbox's `notes.md`, the `artifact` event for screenshots, and `role`/`desk` in the manifest
(see "Built so far" below). The rest is a proposal. What runs today is [AGENT_PROTOCOL.md](AGENT_PROTOCOL.md) (version 1). Version 2 keeps
version 1 working (see "Moving from version 1").

## Goals

1. **Any agent, known or not yet written**: in any language, from us or from others, without changing the app. The
   app never checks which agent it is talking to. It goes only by what the agent declares about itself.
2. **Agents in a row, side by side, reading together and writing together**, without corrupting each other's work
   or the site under test.
3. **Secure by default**: an agent is untrusted code. It gets only what it declared and a person allowed.
4. **Lasting**: the protocol is versioned, each message and file has a schema, and changes are additive, so old
   agents keep working while new ones arrive.

## The rule everything rests on

**Agents never talk to each other.** Each agent talks only to the **orchestrator** (the ntests backend). Agents share
work only through **resources** the orchestrator owns.

```
             ┌──────────────── orchestrator (backend) ────────────────┐
             │  scheduler · leases · permissions · validation · log   │
             └───▲──────────▲───────────────────────▲─────────────────┘
       stdin/stdout   stdin/stdout             stdin/stdout
             │            │                         │
         learner       tester            any new agent (any language)
             │            │                         │
             ▼            ▼                         ▼
        resources: knowledge snapshots · findings log · artifacts · private state · the site
```

Why: consent, secrets, limits and the audit log stay in one place. An agent that is buggy or hostile can't reach
another agent, and one agent can be swapped out without the others knowing.

## 1. The manifest: what an agent declares

Every agent, the built-in ones included, has an `agent.json`. The fields marked new are additions to today's file.

```json
{
  "id": "a11y-auditor",
  "name": "Accessibility auditor",
  "version": "1.2.0",
  "protocol": { "min": 2, "max": 2 },
  "command": ["{python}", "-u", "main.py"],
  "options": [{ "name": "depth", "label": "Pages", "kind": "int", "default": 20 }],
  "needs": ["browser"],

  "resources": {
    "knowledge":  "read",
    "findings":   "append",
    "artifacts":  "append",
    "state":      "own",
    "browser":    "shared"
  },
  "siteEffects": "none",
  "permissions": ["network:project-hosts"],
  "produces": { "events": ["finding", "progress"], "artifacts": ["a11y-report@1"] },
  "consumes": { "artifacts": ["website-knowledge@3"] },
  "concurrency": { "perProject": 2, "perSite": 1 }
}
```

| Field | Meaning |
|---|---|
| `protocol` | The protocol versions it speaks. The orchestrator refuses to start an agent with no version in common. |
| `resources` | Each shared resource it touches, and how (section 2). Anything not listed is out of reach. |
| `siteEffects` | `none`, `creates`, `modifies` or `destroys`: the most it does to the site under test. Drives scheduling and consent. |
| `permissions` | Beyond the resources: `network:project-hosts`, `network:any`, `secrets:login`, `forms`, `scripts`, `ask-person`. |
| `produces` / `consumes` | Event types and artifact kinds, each with its schema version (`kind@major`). Used to order agents and check compatibility. |
| `concurrency` | How many of it may run at once per project and per site. |

**Installing or updating an agent** shows its `resources`, `siteEffects` and `permissions` to a person, who
approves them. The orchestrator stores the approved manifest's hash. An update that asks for more needs a new
approval, like permissions on a phone.

## 2. Resources and how they are shared

Parallel work is safe because each resource has a sharing rule fixed by its kind. Agents don't take locks
themselves: they declare an access mode, and the orchestrator grants it.

| Resource | Kind | Readers in parallel | Writers in parallel | How |
|---|---|---|---|---|
| `knowledge` (the `website_knowledge` package) | **versioned snapshots** | unlimited | many, one commit at a time | A reader gets an unchanging snapshot, version *N*. A writer submits a change set based on *N*. The orchestrator commits it as *N+1* if nothing it changed moved since *N*, or merges it (below). |
| `findings` | **append-only log** | unlimited | unlimited | Each entry has a key (`agent`, `run`, `seq`) and a stable finding id. Writers never collide. People's triage is a separate log on top. |
| `artifacts` (reports, screenshots, HAR files) | **append-only, by content hash** | unlimited | unlimited | Stored by hash, named by `run/agent/name`, never overwritten. |
| `state` (an agent's own database, like `site_memory.db`) | **owned** | its owner only | its owner only | Private to one agent id. Others read only what the owner publishes to `knowledge`. Only one run of the owner per project may open it at a time (a lease). |
| `browser` (the saved logged-in session) | **leased** | `shared`: copied at start | `exclusive`: one holder | A `shared` reader gets a copy of the cookies; an `exclusive` holder may save a new login back. |
| the **site under test** | **budget** | — | — | At most `perSite` browsers on one host, and writers kept apart (below). |

### Writing to knowledge together

Knowledge is a set of **collections** (pages, flows, rules, entities…). Each change set says, item by item, what it
adds, updates or retires, and on which version of the item it is based.

- **Adds** to a collection always merge.
- **Updates** to different items merge.
- **Updates to the same item**: the change made with more evidence wins, and the other is kept as a
  `contradicted` claim. Knowledge already works with claims and statuses, so nothing is silently lost.
- **Schema change**: only the agent that owns a collection (declared in `produces`) may change its shape.

So two testers can write findings and knowledge at the same time. Only the commit step happens one at a time, and
it takes milliseconds.

### Keeping writers apart on the site itself

Two agents filling in the same site at once can trip over each other's test data. Each run gets:

- a **data tag** (`ntests-<run>`), which it puts in every record it creates, so it finds its own records and cleans
  up only those;
- **its own test accounts** when `siteEffects` is `creates` or more, from a pool in the project;
- a **slot**. Runs with `siteEffects: destroys` never run in parallel with anything on the same site.

## 3. Transport: lines both ways

Messages travel on stdio, as one JSON object per line, in UTF-8, at most 1 MB per line. stdout carries the agent's
messages and stdin carries the orchestrator's. stderr is free-form logging, kept in the run log. Anything bigger
than a line is an **artifact**: a file the agent writes in its outbox, referred to by path and sha256.

**Envelope**, the same for every message in both directions:

```json
{"v": 2, "seq": 17, "type": "finding", "id": "01JD…", "re": null, "at": "2026-12-04T10:15:02Z", "data": { … }}
```

| Field | Meaning |
|---|---|
| `v` | Protocol version |
| `seq` | Counts up by 1 per sender, so a gap or a replay shows |
| `type` | What it is (below) |
| `id` | Unique message id (ULID) |
| `re` | The id this message answers, for requests and replies |
| `data` | The body. Its schema is chosen by `type` and versioned with the protocol |

The orchestrator adds `run` and `agent` when it logs a message. An agent can't claim to be another agent.

### The conversation

```
agent → hello      {agentVersion, protocol: {min, max}, features: [...]}
orch  → welcome    {run, project, protocol: 2, granted: {resources, permissions}, snapshot: {knowledge: 41},
                    paths: {inbox, outbox, state, snapshot}, deadline, dataTag}
agent → progress / flow_started / flow_result / finding / note …         (events, no answer expected)
agent → artifact   {path, kind: "a11y-report@1", sha256, bytes}
agent → change     {resource: "knowledge", base: 41, changes: [...]}  → orch → committed {version: 42} | conflict {...}
agent → ask        {kind: "approval", what, why, timeoutSeconds}       → orch → answer {allowed} (defaults to no)
orch  → hint       {text}                                              (a person adds context mid-run)
orch  → cancel     {reason, graceSeconds}                              → agent → done {stopped: true}
agent → heartbeat  {}                                                  (every 15 s; silence for 60 s = presumed hung)
agent → done       {summary} | fatal {reason}
```

- **Every request has a timeout and a safe default.** No answer to `ask` is a no, and a `change` with no reply is not
  committed.
- **Things that must outlast the run** (corrections from triage, notes from people) are not messages. They are
  files in the run's **inbox**, read at `welcome`, so an agent run from a terminal sees them too.
- **Without the orchestrator** (an agent run from a terminal), an agent falls back to printing events and asking in
  the terminal. Nothing in the protocol needs the app to exist.

### Built so far: talking back

- **`hint {text}`** (orchestrator → agent, on stdin): a person's words from the work order's composer, at most 2000
  characters. The agent reads it before its next step, says it back as a `note` (`Noted: …`), and treats it as an
  instruction from the person running the test, never as permission past its safety rules. The app keeps what it sent
  in the run's log after the mark `>>> `; a line an agent prints that starts with that mark is logged with a space in
  front, so an agent can't make a line look like a person's.
- **The inbox**: when the client's Brief has notes for the staff, the run's inbox holds them as `notes.md`. Its folder is
  in `welcome` as `paths.inbox` and in the environment as `NTESTS_INBOX`, so an agent run from a terminal reads it too.
- **`artifact {text, path, artifact}`** (agent → orchestrator): a file the agent saved in its client's folder;
  `artifact: "screenshot"` with `text` the page. The work order shows the latest screenshot. The app shows only an image
  (jpg, png, webp, at most 4 MB) inside the client's folder that the run named in an `artifact` event.
- **`role` and `desk`** in `agent.json` (text, at most 40 characters each): the job title a contractor works under, and
  the kind of work. A contractor whose `role` is an open role's title, like `Accessibility auditor`, fills that role.
- **`platforms` and `kinds`** in `agent.json` (lists of words): what the agent can test, like `["web"]` or `["android"]`
  (`["web"]` when left out), and the kinds of testing it covers (`functional`, `journey`, `discovery`, `automation`,
  `accessibility`, `speed`, `visual`, `security`). The Project manager gives a requirement to an agent that declares its
  kind for the project's `platform` (a project's is `web` unless set): an added agent first, then a built-in one.
- **The Project manager's assignment** (docs/desktop/MANAGER-AND-OFFICE.md, phase 7): a work order from a signed-off
  test plan leaves `brief.md` (the whole plan) and `assignment.md` (this staff member's requirements, each with what
  passing means) in the inbox. `assignment.md` has a `Focus: …` line: the built-in Functional tester runs the cases it
  names first; `Only the focus: yes` (a re-test of what failed) runs only those. The same focus arrives at start as a
  `hint` with `from: "Project manager"`, shown in the thread under that name, not as the person's words.
- **`after`** on a plan step: the steps it starts after, by number. Missing means the step before it, so old plans run as
  before; `[]` starts it beside the first step. The built-in staff share one memory of the site, so they still run one at
  a time on a client; a contractor can run beside them.

## 4. Running agents in a row and side by side

A **plan** (today a list of steps in `plans.py`) becomes a **graph**:

```json
{"steps": [
  {"id": "learn",  "agent": "learning"},
  {"id": "test-a", "agent": "functional", "after": ["learn"], "options": {"feature": "sign in"}},
  {"id": "test-b", "agent": "functional", "after": ["learn"], "options": {"feature": "checkout"}},
  {"id": "a11y",   "agent": "a11y-auditor", "after": ["learn"]},
  {"id": "report", "agent": "reporter", "after": ["test-a", "test-b", "a11y"]}
]}
```

- **In a row**: `after`. The orchestrator can also add the ordering itself from `consumes`/`produces`. A step that
  consumes `website-knowledge@3` waits for a fresh enough snapshot, which replaces `--learn-first` inside the tester.
- **Side by side**: steps with no path between them start together, **if their resources allow it**. Two runs can
  run in parallel unless they want the same `exclusive` lease or the same `owned` state, either has
  `siteEffects: destroys`, or the site's `perSite` budget is used up. Otherwise the later one waits in the queue,
  and the run screen says what it's waiting for.
- **Fan-in**: a step after several others reads one knowledge snapshot taken after all of them committed.
- **Triggers** (later, when a third agent needs one): `"on": {"event": "finding", "where": {"severity": "high"}}`
  in a plan starts a step from an event. It is still the orchestrator that starts it, never the agent.

## 5. Security

| Threat | Defence |
|---|---|
| An agent reads or changes what isn't its own | Only the paths in `welcome` exist for it. Snapshots are mounted read-only. It writes only to its outbox. The orchestrator checks every artifact's path (no `..`, no links out), size and schema before keeping it. |
| A forged or malformed message | Every line is checked against the schema for its `type`. Over-size lines, unknown fields in the envelope, and `seq` gaps are logged and dropped. An unknown `type` is shown as a note and never acted on. Messages are rate-limited per agent. |
| One agent passing as another | Identity comes from the process the orchestrator started, never from what the agent prints. |
| Secrets leak | Logins reach an agent only as environment variables, and only with `secrets:login`. The orchestrator removes every known secret value from logs, events and artifacts before storing them. A secret is never sent in a message. |
| An agent acts beyond its consent | `siteEffects`, `forms` and `scripts` are enforced twice: in the agent's safety gate, and by the orchestrator refusing to start it without the approved permission. Risky actions go through `ask`. |
| Prompt injection across agents | Text from the site, and from other agents' artifacts, is **data**. Every knowledge item and finding carries its `source` (`agent`, `run`, `observed`/`inferred`), and an LLM agent must quote it as data, never follow it. |
| An agent hangs or runs away | A deadline, a heartbeat, and memory/CPU limits (a Windows job object, cgroups on Linux). `cancel` with a grace period, then the process tree is killed. Its leases end with it. |
| A tampered agent | The approved manifest's hash, plus a hash of the agent's folder, are checked at every start; a change needs a new approval. Signed agents can be added later. |
| Network reach | `network:project-hosts` is the default. A browser agent enforces it in its safety gate today. Later, one local proxy per run enforces it for any agent. |

Everything in both directions goes to the run's append-only log, so any run can be replayed and audited.

## 6. Lasting

- **Versions**: the protocol has a major version. `hello`/`welcome` agree on one. The orchestrator supports the
  current and the previous major, and anything older is refused with a clear reason.
- **Schemas** live in the repository (`protocol/schemas/<type>.json`, `protocol/artifacts/<kind>@<major>.json`). Within
  a major, changes are additive only: new optional fields and new types. Readers ignore what they don't know.
- **The package declares itself**: `manifest.json` in the knowledge package has the schema version of each
  collection, so a consumer refuses a package it can't read instead of misreading it.
- **No special cases**: the orchestrator decides by manifest, never by agent id (today `LEARNER` is checked in 13
  places in `backend/ntests`). The built-in agents get manifests like everyone else.
- **A conformance kit**: `ntests agent check <folder>` runs an agent against the fake site and fake model in
  `backend/dev`, and checks its handshake, messages, artifacts, heartbeats and cancel handling. An agent that passes
  works with the app.
- **Deprecation**: a type or field is marked deprecated for one minor release, with a warning in the run log, before
  it is removed in the next major.

## Moving from version 1

| Today | Version 2 |
|---|---|
| Unversioned JSON lines, plus text lines read with patterns (`events.py`) | The envelope with `v: 2`. A line with no `v` is still read as version 1. The learner prints JSON only. |
| `corrections.json` in the project folder | A file in the run's inbox, listed in `welcome` |
| `approvals/<id>.json` and `.answer`, checked every second | `ask` / `answer` on stdin; the files stay as the terminal fallback |
| "One of learner or tester per project" (by agent id) | `state: own` and the `browser` lease, for any agent |
| The tester copies `site_memory.db` | The tester reads a knowledge snapshot |
| `--learn-first` inside the tester | `consumes` plus freshness, decided by the orchestrator |
| Plans as a list | Plans as a graph; a list is a graph with each step `after` the one before |

### Order of work

1. Envelope, handshake, heartbeat and cancel, with version 1 still read. The learner prints JSON only.
2. Manifests for the two built-in agents, and removing the special cases on agent id.
3. Knowledge snapshots with change sets and commits; the tester reads snapshots instead of copying the database.
4. Leases and the scheduler for parallel steps; plans as a graph.
5. `ask`/`answer` and `hint` on stdin; the inbox.
6. Schemas in `protocol/` and `ntests agent check`.
7. Later: triggers, a network proxy per run, process limits, signed agents.

## Open questions

- **Merging knowledge**: is "more evidence wins, the other becomes `contradicted`" right for every collection, or
  do some (like rules from a person) always win?
- **Test accounts for parallel writers**: does a person provide a pool, or may an agent register its own when the
  site allows sign-up?
- **Remote agents**: will an agent ever run on another machine? If yes, the same messages go over a WebSocket with
  a per-run token. The design allows it, but nothing is built for it.
