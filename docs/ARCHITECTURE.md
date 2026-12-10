# Architecture

ntests is three parts in one repository. Each has one job, and they meet at two documented points: a command line
and a folder of JSON files. The same picture, interactive and with links to the source lines:
[architecture/ntests-architecture.html](architecture/ntests-architecture.html), drawn from
[architecture/candidate.json](architecture/candidate.json) with Archify (`archify finalize architecture`).

```
 apps/desktop  (React screens)  in the desktop window (desktop.py) or a browser       the ntests command (cli.py)
        |  POST /api/<command>, GET /api/events (server.py, 127.0.0.1)                     |
        v                                                                                  v
 +--------------------------------------------------------------------------------+
 | backend/ntests  (Python)                                                       |
 |   app.db: projects, runs, findings triage, plans, settings, notifications      |
 |   runner: starts an agent, saves every line it prints, turns lines into events |
 |   knowledge: reads the package the agents export                               |
 |   secrets: test logins in the OS keychain                                      |
 +--------------------------------------------------------------------------------+
        | 1. runs                                         ^ 2. reads
        v                                                 |
 python -m qa_agents.cli learn|test <project> ...    <data>/projects/<project>/website_knowledge/*.json
        |
 agents/qa_agents  (Python): learning agent, functional tester, knowledge, safety gate
 agents/vendor/browser_use: the browser-use library they drive
```

| Folder | What lives there | Language |
|---|---|---|
| `apps/desktop/src` | Screens. They talk only to `src/api/client.ts` | TypeScript, React |
| `backend/ntests` | Everything the app knows and does (`api.py`: one function per command), shared by the desktop and the CLI | Python |
| `backend/ntests/server.py` | The API over HTTP on 127.0.0.1, with run updates as server-sent events; serves the built screens too | Python |
| `backend/ntests/desktop.py` | The desktop app: the screens in an Edge WebView2 window (pywebview), tray, close guard, notifications | Python |
| `backend/ntests/cli.py` | `ntests` for terminals and CI, and `ntests serve` | Python |
| `backend/dev` | A fake `qa` CLI and an example agent, for tests and for UI work without a browser or a model | Python |
| `agents/qa_agents` | The agents and their `qa` command line | Python |
| `agents/vendor/browser_use` | The browser-use library, kept apart from our code; patched in a few places | Python |
| `agents/benches` | Benchmarks on local sites with answer keys, and on approved real sites | Python |

## 1. Starting an agent

The backend runs the built-in agents through the agents' own command line, in `agents/`:

```
python -u -m qa_agents.cli learn <project id> --url <url> --json --visits N --actions N [--watch] [--allow-forms] [--field name=value]...
python -u -m qa_agents.cli test  <project id> --url <url> --json [--feature X] [--suite smoke|full] [--resume] [--learn-first] [--no-confirm] [--watch] [--allow-forms]
python -u -m qa_agents.cli audit <project id> --url <url> --json --only <specialist> [--test-environment] [--browsers ...] [--locales ...]
```

| Environment | Value |
|---|---|
| `PYTHONPATH` | `agents` and `agents/vendor` |
| `QA_WORKSPACE` | `<data>/projects`: one folder per project id |
| `QA_LOGIN_USERNAME`, `QA_LOGIN_PASSWORD` | the project's login from the OS keychain; never written to a file |
| `LOCAL_LLM_BASE_URL` | the model address from Settings |

`--url` makes the agents' project or brings it up to date, so the app's project is the only one anybody edits.
The learner and the tester share one memory of the site, so only one of them runs on a project at a time.

Other agents are folders under `<data>/agents` with an `agent.json` (see [AGENT_PROTOCOL.md](AGENT_PROTOCOL.md)).

## 2. What an agent prints

One JSON object per line. The built-in agents print version 2 envelopes ([AGENT_PROTOCOL_V2.md](AGENT_PROTOCOL_V2.md)):
`hello` first, then `flow_started`, `flow_result`, `finding`, `done`, `fatal` and the rest, with a `heartbeat` every
15 s. After a hello, a plain line is only output. A version 1 agent's readable lines (`=== Run 2: ...`, `Trying [5]
Sign in`) are still understood by `backend/ntests/events.py`. The backend sends `welcome` on stdin at start and
`cancel` when a person stops the run; a run silent for 60 s gets a note that it may be stuck. A `finding` becomes a
project finding that can be triaged. With `--json`, the agents exit 0 when they did their work, bugs or not.

## 3. What the app reads

After every visit the learner exports `website_knowledge/` next to its database. The app reads only this package
(`backend/ntests/knowledge.py`), so the agents' tables can change freely.

| File | Used for |
|---|---|
| `manifest.json` | that the package exists, its schema version |
| `website_profile.json` | what the site is for, its main journeys, open questions |
| `structure/pages.json` | pages, their purpose and confidence |
| `behaviour/flows.json` | every flow: goal, verdict, importance, what it needs and makes |
| `behaviour/workflows.json` | journeys across flows |
| `behaviour/operations.json` | each form as an operation: kind (create, search, sign-in...), fields with their declared and learned constraints, request, success, where the result shows |
| `evidence/observations.json` | every flow run (passwords masked): per-visit verdicts and what changed |
| `application_data/validation_rules.json`, `business_knowledge/business_rules.json` | rules the site showed, as claims with a status |
| `application_data/test_data.json`, `data_flow.json` | accounts the agents made, values that travel between pages |
| `behaviour/data_checks.json`, `behaviour/surprises.json` | checks that failed, controls that behaved differently |
| `history/visits.json` | each visit's actions and model use |
| `intelligence/corrections.json` | what a person said about findings, as the learner took it in |
| `quality/pages.json` | each kind of page's accessibility failures, speed past Google's "poor" lines, and how much its look changed since the visit before; findings `accessibility`, `slow_page`, `looks_different` |
| `components/component_inventory.json` | names of controls, to show rules and data flow by name |

Every piece of knowledge is a claim with evidence and a status (observed, inferred, unverified, contradicted,
stale); see `agents/qa_agents/learning_agent/knowledge.py`.

The other way, from the app to the learner: triaging a finding about a flow (`ntests triage`, or the Findings screen)
writes `<data>/projects/<id>/corrections.json`, which the learner reads before each visit
(`agents/qa_agents/learning_agent/understanding/corrections.py`). "Not a bug" on a failed flow makes the failure the
agent's own; on accepted bad input it makes that input accepted on purpose; on a regression it makes the change intended.
"Fixed" runs the flow first on the next visit, and a fix that didn't hold reopens the finding.

## 4. Runs that end early

Each run keeps the `RunOptions` it started with (`runs.options`). A run that ends without a `done` or `fatal` event and
without a Python traceback, or with exit 75 (the agent stopped part way, say the model server went away), is
**interrupted**, not failed; the app closing marks its runs interrupted too (`runner.recover`). `runner.resume`
(`ntests resume`, `resume_run`, the work order's Resume button) starts a new run in the same group: the learner with
the visits it had left, a tester with `--resume`. The functional tester appends each finished case to
`test_runs/<run>/checkpoint.jsonl`; `--resume` reuses the newest run of that feature and suite that never wrote
`results.json`, with its knowledge snapshot and memory, and runs only the cases not in the checkpoint. Each case has a
browser of its own, started again once if it fails to start, and the model is checked before each case.

## 5. Lines and the release gate

A plan (a **line** in the app) runs steps in order (`plans.py`), on a schedule while the app or `ntests serve` runs.
With `gate` set, its end runs `gate.judge` on the job's results as the build its steps name, or `<line>-<date>`; every
verdict is kept (`gates` table) as the build history. A testers' step may run `--suite smoke`: the main journeys,
features and access cases seen working, at most 15. A case the gate finds flaky is listed in the client's quarantine
(`settings` key `quarantine:<project>`) for the owner: `quarantined` turns its failures into a risk, `kept` counts
them again (`gate.hold_quarantined`).

## Setup

`setup.ps1` makes `.venv` at the root (which `health.python_for` and the `.cmd` launchers prefer), installs the agents
and the backend into it, builds the screens, and checks for a browser (`health.find_browser`) and the model file.
`-Offline` downloads nothing, for the release check from a fresh clone. The app's first screen shows the same checks.

## Where data lives

| What | Where |
|---|---|
| The app's records | `<data>/app.db`; `<data>` is the user's data folder `ntests`, or `NTESTS_HOME` |
| What the agents learned and tested, per project | `<data>/projects/<id>/`: `site_memory.db`, `website_knowledge/`, `test_runs/` |
| Run logs | `<data>/runs/<run id>.log` |
| The agents on their own (`agents\qa.cmd`) | `workspace/projects/` in the repository (git-ignored), or `QA_WORKSPACE` |

## Safety

The safety gate is code in `agents/qa_agents/exploration/safety.py` and decides what the browser may do: forms only
when the project allows them, no payments, deletions, card, bank or ID fields on real sites. Page text is data, never
instructions. Logins live in the OS keychain and reach an agent only through its environment.

With "Ask me before risky actions" (`--ask-before-risky SECONDS`), an action the gate refuses as consequential (delete,
pay, publish, security settings, a submit of unclear intent) waits for a person instead: an `approval_needed` event,
answered with Allow or Refuse in the run (`answer_approval`, which writes `<data>/projects/<id>/approvals/<id>.answer`),
or typed in a terminal. No answer in time is a no. What the gate refuses outright, like another site, is never asked.
The site's own OK/Cancel boxes are answered by the same gate: OK on "Save changes?", Cancel on "Delete this record?".

The backend answers only on 127.0.0.1, and every request must carry the token made at start (the desktop app puts it
in its window's link; `ntests serve` prints it) (`X-Ntests:
<token>`, or `?token=` for the event stream; `--token` or `NTESTS_TOKEN` to fix it), so other programs on the machine
can't drive it. Browsers must also come from an `--allow-origin`. The screens take the token from the link it prints.
