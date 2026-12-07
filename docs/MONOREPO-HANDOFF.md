# Handoff: building the ntests monorepo (desktop app + backend + agents)

Written 2026-12-01 while the work was in progress, so another session can finish it. Read this first, then
`git log --oneline -10` to see what was committed after it was written.

> **Since 2026-12-07 the backend is Python** (`backend/ntests`) and the desktop shell is pywebview, because Smart App
> Control blocks every Rust build on this machine: see [desktop/PYTHON-PORT.md](desktop/PYTHON-PORT.md). The Rust and
> Tauri paths below (`backend/core`, `backend/cli`, `src-tauri`, `*.rs`) are history; each has a Python module of the
> same name in `backend/ntests` (`runner.rs` is `runner.py`, `knowledge.rs` is `knowledge.py`, and so on).

## The request

> Build a desktop application on this backend project using Tauri. Connect both, and redesign the codebase structure
> with a proper frontend and backend; add any folders needed. Make it maintainable and understandable.

The user chose (asked and answered):

1. **One monorepo**: `E:\Research_Proects\ntests`, with both git histories kept.
2. **Contract = the `qa` CLI + the knowledge package**: the desktop runs the agents' `qa` command with JSON-lines
   output, and reads the exported `website_knowledge/` package. It never reads the agents' SQLite database.

## Where things came from

| Before | Now |
|---|---|
| `E:\test-dots-app\desktop\testing-company` (Tauri + React + Rust, "ntests", git `main`) | `apps/desktop/`, `backend/core`, `backend/cli`, `backend/dev`, root `Cargo.toml` |
| `E:\Research_Proects\browser-kernal\browser_use` (our agents mixed into a copy of browser-use, git `master`) | `agents/qa_agents/` (ours), `agents/vendor/browser_use/` (the library), `agents/benches/`, `agents/scripts/` |

The old folders are untouched (their last commits: desktop `b398df0`, agents `0ea5c63` + a docs commit). The monorepo
was made with `git read-tree --prefix` merges, so `git log` shows both histories.

## Layout

```
ntests/
  apps/desktop/            React screens (src/) and the Tauri shell (src-tauri/)
  backend/core/            Rust: app.db, projects, runs, agents, findings, reading the knowledge package
  backend/cli/             the ntests command (also `ntests serve`, the same API over HTTP)
  backend/dev/fake-agent/  a stand-in for the qa CLI (qa_agents/cli.py) for tests and UI work without a browser
  backend/dev/example-agent/  an example added agent (agent.json)
  agents/qa_agents/        our Python package: learning_agent, functional, knowledge, exploration, llm, cli.py,
                           events.py (JSON lines), paths.py (where data goes)
  agents/vendor/browser_use/  the browser-use library, kept apart from our code
  agents/benches/          run_accuracy_check, run_site_bench, run_functional_bench, run_llm_eval, run_release_checks
  agents/scripts/start_llm.ps1, agents/qa.cmd, agents/pyproject.toml
  docs/                    AGENT_PROTOCOL.md, agents/ (agent docs), desktop/ (plan, screenshots), this file
  workspace/               git-ignored: data when the agents run on their own (QA_HOME)
```

Python imports changed from `browser_use.learning_agent` etc. to `qa_agents.learning_agent`, `qa_agents.functional`
(was `browser_use.agents.functional`), `qa_agents.llm.inference` / `qa_agents.llm.llm_readiness` (were
`browser_use.agents.*`), `qa_agents.cli` (was `qa_cli.py`), `qa_agents.learning_agent.run` (was
`run_learning_agent.py`). `browser_use.*` imports of the library itself are unchanged.

## The contract (what connects the desktop to the agents)

**Start.** For the built-in agents the backend (`backend/core/src/runner.rs`, `builtin_command`) runs, in `agents/`:

```
python -u -m qa_agents.cli learn|test <project id> --url <url> --json [--watch] [--allow-forms] [--field name=value]...
   learn: --visits N --actions N        test: [--feature X] [--learn-first] [--no-confirm]
env: PYTHONPATH=agents;agents/vendor   QA_WORKSPACE=<data>/projects   LOCAL_LLM_BASE_URL
     QA_LOGIN_USERNAME / QA_LOGIN_PASSWORD from the OS keychain (a login keyword containing "pass" is the password)
```

`--url` makes or updates the qa project (`_given_project` in cli.py), so the app's project is the only one edited.
A login given in the environment is used and never written to disk (`GIVEN_LOGIN`).

**Output.** `--json` turns on `qa_agents/events.py`: `flow_started`, `flow_result` (verdict), `finding`, `done`,
`fatal`, one JSON object per line (docs/AGENT_PROTOCOL.md). The learner's own text lines (`=== Run N`, `Trying [5] ...`)
are still parsed by `backend/core/src/events.rs`; to avoid double counting, `qa learn` emits no JSON `visit`, and
`qa test` prints its case lines only as JSON when `--json` is on. With `--json`, `qa test` exits 0 even when it found
bugs (the findings say so); without it, exit 1 still lets CI stop on bugs.

**Read.** `backend/core/src/knowledge.rs` reads `<data>/projects/<id>/website_knowledge/*.json`. Added to the export
(`agents/qa_agents/learning_agent/knowledge.py`) for the app: in `behaviour/flows.json` importance, status,
last_result, times_done, requires, produces; `behaviour/workflows.json` times_run; new files `history/visits.json`
(per-visit actions and LLM use), `behaviour/data_checks.json`, `behaviour/surprises.json`.

**Agents.** Three built-ins in `backend/core/src/agents.rs`: `learning` (Site learner, options are RunOptions' own
fields), `functional` (Functional tester, options in `values`: feature, learnFirst, confirm, headless, allowForms) and
`playwright` (Playwright tests: `qa repair-tests`, or `qa export-tests` when `values.repair` is false; also actions,
headless, allowForms). They share one site memory, so only one of them runs on a project at a time. Added agents (folders with
`agent.json` under `<data>/agents`) work as before.

**Folders.** `health::agent_dir(settings)`: the agents folder set in Settings if it holds `qa_agents/cli.py`, else the
repository's own `agents/` (found from `CARGO_MANIFEST_DIR`), so a checkout needs no setting.

## Status

Done and verified (commits `4156633` restructure, `8a12719` contract, then the docs commit; check `git log`):

- [x] Commit pending work in both old repos
- [x] Monorepo with both histories, laid out as above
- [x] Python split into `qa_agents` + `vendor/browser_use`, imports and paths fixed; 348 Python tests pass
- [x] `qa` CLI: `--url/--allow-forms/--field/--json`, login from env, JSON events, exit codes; tests added
- [x] Package export extended (visits, data checks, surprises, flow state)
- [x] Rust: paths per project id, health finds agents folder, two built-in agents, runner builds qa commands,
      knowledge.rs reads the package; fake agent rewritten as a fake `qa_agents`; runner test covers learn + test +
      package read-back. `cargo test -p ntests-core -p ntests-cli` passes (16 tests, in WSL), Tauri crate type-checks
- [x] Screens: types (Page.confidence, no beliefs), Knowledge pages and field rules, no vision toggle, tester name;
      `pnpm build` passes
- [x] Docs: README.md, docs/ARCHITECTURE.md, agents/README.md, AGENT_PROTOCOL.md, agent docs paths; CI has three jobs
- [x] `agents/pyproject.toml` builds one wheel with both packages (checked with `pip wheel`)
- [x] Browser profiles that tests write to `agents/vendor/browser_use_data/` are git-ignored, and were removed from
      the two new commits' history

Left to do:

- [x] One real learner visit through the backend's exact command line (headless, local chain site, 1 visit, 12
      actions): exit 0, one `done` JSON event, 26 package files including `history/visits.json` (11 actions, 77
      pages/elements, 11 model calls, 128 s of model time), 50 flows found, 1 tried
- [x] The desktop app opens on this machine since the Python port: `backend
tests-desktop.cmd`.
- [x] Old data: every project in `E:\Research_Proects\browser-kernal\qa_workspace` was copied (not moved) to
      `workspace\projects\` on 2026-12-02 and opens with `qa`. The copies' file times are the copy's, so "Learned" shows
      2026-12-02. The desktop app's database had no projects, so nothing was lost there; it reads `<data>/projects/<id>/`.

## How to verify each part

```
cd E:\Research_Proects\ntests\agents;  python -m pytest -q -m "not slow"        # Python, ~2.5 min
.\agents\qa.cmd doctor                                                          # qa CLI wiring
cd E:\Research_Proects
testsackend;  python -m pytest ntests/tests          # backend and CLI
cd apps\desktop; pnpm install; pnpm build                                       # screens
```

Editing files from bash heredocs mangled backslashes and quotes several times
in this session: write a small Python script to a file and run it instead.

## Rules that still hold (from the user)

Headless site runs unless asked; 2-3 visits; forms and test accounts only on Toolshop, ParaBank and the OrangeHRM
demo (and local sites); no paying, deleting or CAPTCHAs; card, bank and ID fields stay blocked; commit when tested;
report numbers honestly.
