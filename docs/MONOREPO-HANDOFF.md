# Handoff: building the ntests monorepo (desktop app + backend + agents)

Written 2026-12-01 while the work was in progress, so another session can finish it. Read this first, then
`git log --oneline -10` to see what was committed after it was written.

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

**Agents.** Two built-ins in `backend/core/src/agents.rs`: `learning` (Site learner, options are RunOptions' own
fields) and `functional` (Functional tester, options in `values`: feature, learnFirst, confirm, headless, allowForms).
The two share one site memory, so only one of them runs on a project at a time. Added agents (folders with
`agent.json` under `<data>/agents`) work as before.

**Folders.** `health::agent_dir(settings)`: the agents folder set in Settings if it holds `qa_agents/cli.py`, else the
repository's own `agents/` (found from `CARGO_MANIFEST_DIR`), so a checkout needs no setting.

## Status

Done and verified (commit `3713660` = restructure; the contract work is in the commit after it, or uncommitted if
this session stopped first; check `git status`):

- [x] Commit pending work in both old repos
- [x] Monorepo with both histories, laid out as above
- [x] Python split into `qa_agents` + `vendor/browser_use`, imports and paths fixed; 348 Python tests pass
- [x] `qa` CLI: `--url/--allow-forms/--field/--json`, login from env, JSON events, exit codes; tests added
- [x] Package export extended (visits, data checks, surprises, flow state)
- [x] Rust: paths per project id, health finds agents folder, two built-in agents, runner builds qa commands,
      knowledge.rs reads the package; fake agent rewritten as a fake `qa_agents`; runner test covers learn + test +
      package read-back. `cargo test -p ntests-core -p ntests-cli` passes (in WSL), Tauri crate type-checks
- [x] Screens: types (Page.confidence, no beliefs), Knowledge pages and field rules, no vision toggle, tester name;
      `pnpm build` passes
- [x] Agent docs paths updated (cli-commands, demo, handoff, learning_agent README); PLAN.md points to ARCHITECTURE.md

Left to do:

- [ ] `docs/ARCHITECTURE.md`: the layout and the contract above, as a standing document (this file's middle part
      can be moved there)
- [ ] Root `README.md`: what it is, layout, first setup, how to run each part, tests (merge in
      `docs/desktop/README.old.md`, then delete that file)
- [ ] `docs/AGENT_PROTOCOL.md`: say the two built-ins are the qa CLI; `agents/README.md` short map of qa_agents and
      vendor (note which vendor files we patched: `git log --follow` on agents/vendor/browser_use/agent and browser)
- [ ] `.github/workflows/ci.yml`: still the old single-repo job. Make three jobs: Python (`cd agents; pip install -e
      ".[dev]"; python benches/run_release_checks.py --quick`), Rust (`cargo test -p ntests-core -p ntests-cli`),
      screens (`cd apps/desktop; pnpm install; pnpm build`)
- [ ] Final check: Python suite (`cd agents; python -m pytest -q -m "not slow"`), Rust tests in WSL, `pnpm build`,
      then one real run: `ntests serve` or `pnpm tauri dev` is blocked by Smart App Control on Windows, so the
      realistic check is `cargo run -p ntests-cli` in WSL against the fake agent, plus `agents\qa.cmd learn <name>
      --url http://127.0.0.1:<port>/ --json --visits 1 --actions 10` against a local site, headless
- [ ] Commit, and tell the user: the old data in `E:\Research_Proects\browser-kernal\qa_workspace` is not moved; copy
      a project folder into `workspace\projects\` to keep using it from the CLI. Desktop projects made before this
      change were read by host under `<data>/sites/`; they now read `<data>/projects/<id>/` and show empty until
      learned again.

## How to verify each part

```
cd E:\Research_Proects\ntests\agents;  python -m pytest -q -m "not slow"        # Python, ~2.5 min
.\agents\qa.cmd doctor                                                          # qa CLI wiring
wsl -e bash -lc 'cd /mnt/e/Research_Proects/ntests && CARGO_TARGET_DIR=$HOME/ntests-target cargo test -p ntests-core -p ntests-cli'
wsl -e bash -lc 'cd /mnt/e/Research_Proects/ntests && sed "s/\r$//" backend/dev/check-tauri.sh > /tmp/c.sh && bash /tmp/c.sh'   # Tauri type-check
cd apps\desktop; pnpm install; pnpm build                                       # screens
```

Windows' Smart App Control blocks `cargo build` on this machine ("An Application Control policy has blocked this
file"), which is why Rust runs in WSL. Editing files from bash heredocs mangled backslashes and quotes several times
in this session: write a small Python script to a file and run it instead.

## Rules that still hold (from the user)

Headless site runs unless asked; 2-3 visits; forms and test accounts only on Toolshop, ParaBank and the OrangeHRM
demo (and local sites); no paying, deleting or CAPTCHAs; card, bank and ID fields stay blocked; commit when tested;
report numbers honestly.
