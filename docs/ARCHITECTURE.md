# Architecture

ntests is three parts in one repository. Each has one job, and they meet at two documented points: a command line
and a folder of JSON files.

```
 apps/desktop  (React screens + Tauri shell)          backend/cli  (the ntests command, `ntests serve`)
        |  invoke / events                                   |
        v                                                    v
 +--------------------------------------------------------------------------------+
 | backend/core  (Rust)                                                           |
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
| `apps/desktop/src-tauri` | The desktop shell: each command calls `ntests_core::api` | Rust |
| `backend/core` | Everything the app knows and does, shared by the desktop and the CLI | Rust |
| `backend/cli` | `ntests` for terminals and CI, and `ntests serve` (the same API over HTTP on 127.0.0.1) | Rust |
| `backend/dev` | A fake `qa` CLI and an example agent, for tests and for UI work without a browser or a model | Python |
| `agents/qa_agents` | The agents and their `qa` command line | Python |
| `agents/vendor/browser_use` | The browser-use library, kept apart from our code; patched in a few places | Python |
| `agents/benches` | Benchmarks on local sites with answer keys, and on approved real sites | Python |

## 1. Starting an agent

The backend runs the built-in agents through the agents' own command line, in `agents/`:

```
python -u -m qa_agents.cli learn <project id> --url <url> --json --visits N --actions N [--watch] [--allow-forms] [--field name=value]...
python -u -m qa_agents.cli test  <project id> --url <url> --json [--feature X] [--learn-first] [--no-confirm] [--watch] [--allow-forms]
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

One JSON object per line, as in [AGENT_PROTOCOL.md](AGENT_PROTOCOL.md): `flow_started`, `flow_result`, `finding`,
`done`, `fatal`. The learner also prints readable lines (`=== Run 2: ...`, `Trying [5] Sign in`) that
`backend/core/src/events.rs` understands; a line it doesn't know is kept and shown as output. A `finding` becomes a
project finding that can be triaged. With `--json`, the agents exit 0 when they did their work, bugs or not.

## 3. What the app reads

After every visit the learner exports `website_knowledge/` next to its database. The app reads only this package
(`backend/core/src/knowledge.rs`), so the agents' tables can change freely.

| File | Used for |
|---|---|
| `manifest.json` | that the package exists, its schema version |
| `website_profile.json` | what the site is for, its main journeys, open questions |
| `structure/pages.json` | pages, their purpose and confidence |
| `behaviour/flows.json` | every flow: goal, verdict, importance, what it needs and makes |
| `behaviour/workflows.json` | journeys across flows |
| `evidence/observations.json` | every flow run (passwords masked): per-visit verdicts and what changed |
| `application_data/validation_rules.json`, `business_knowledge/business_rules.json` | rules the site showed, as claims with a status |
| `application_data/test_data.json`, `data_flow.json` | accounts the agents made, values that travel between pages |
| `behaviour/data_checks.json`, `behaviour/surprises.json` | checks that failed, controls that behaved differently |
| `history/visits.json` | each visit's actions and model use |
| `components/component_inventory.json` | names of controls, to show rules and data flow by name |

Every piece of knowledge is a claim with evidence and a status (observed, inferred, unverified, contradicted,
stale); see `agents/qa_agents/learning_agent/knowledge.py`.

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
