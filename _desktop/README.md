# ntests

AI agents that learn and test any website you build. A desktop app and a CLI over one Rust backend. The agents are the
Python project (`browser_use`); ntests only **runs** them through their command line and **reads** what they store, so
the Python project never changes for it. The full plan, including what comes later, is in [docs/PLAN.md](docs/PLAN.md).

```
src/                 The app's screens (React). Talk only to src/api/client.ts
src-tauri/           Tauri shell: each command calls ntests-core's api
crates/core/         The backend: app.db, runs of the agents, their memory, findings, reports, keychain logins
crates/cli/          The ntests command, including `ntests serve` (the same commands over HTTP on 127.0.0.1)
dev/fake-agent/      A stand-in for run_learning_agent.py that replays a recorded real run, for development and tests
```

## First setup

Set the agents folder (the one holding `run_learning_agent.py`) in the app's Settings, or:

```bash
ntests settings set agent-dir E:\Research_Proects\browser-kernal\browser_use
ntests doctor
ntests agents        # every agent and whether it's ready; ntests agents off|on <id>
```

To add an agent, put it in a folder under `<data folder>/agents` with an `agent.json`; the Agents page shows an example.

Python is found in a `.venv` next to or above that folder unless set. The model address defaults to the local
llama-server at `http://127.0.0.1:8080/v1`; a run starts it when it is down.

## Running

```bash
pnpm install
pnpm tauri dev                      # the desktop app
cargo run -p ntests-cli -- doctor   # the CLI
cargo test -p ntests-core           # backend tests, including a real run of dev/fake-agent
pnpm build                          # type check and build the screens
pnpm tauri build                    # installer
```

The screens also run in a browser against the real backend, which is how they are checked during development:

```bash
ntests serve --allow-origin http://localhost:1420
pnpm dev                            # http://localhost:1420
```

To try runs without a browser or a model, point the agents folder at `dev/fake-agent`. It leaves a small site memory
like the real agents. `NTESTS_FAKE_BREAK=register` breaks matching flows from the second visit, to see a regression.
`NTESTS_FAKE_JSON=1` also prints findings as JSON lines, the format any agent can use (docs/AGENT_PROTOCOL.md).
`NTESTS_FAKE_DELAY=0.05` makes
it fast. `NTESTS_HOME` moves the whole data folder, for trying things without touching your real projects.

## CLI

```bash
ntests project add --name Shop --url https://staging.example.com/ --env staging [--forms]
ntests project login Shop password        # value read from stdin, kept in the OS keychain
ntests run Shop --visits 2 --headless     # streams what the agents do; exit 2 if flows did not work, 3 if one broke
ntests run Shop --agent example-checker --set level=AAA   # another agent; exit 2 on a high finding
ntests plan add Shop --name Nightly --step learning --step example-checker --schedule "daily 02:00"
ntests plan run Shop Nightly              # every step in order, same exit codes; for CI or cron
ntests run Shop --json                    # one JSON object per line, for CI tools
ntests show Shop                          # what the agents understood
ntests findings Shop [--json]
ntests triage Shop <finding-id> not_a_bug "by design"
ntests report Shop -o report.md
```

## Windows: Smart App Control

With Smart App Control on, Windows refuses to run newly built programs that aren't signed, including Rust's build
scripts, so `cargo build` fails with "An Application Control policy has blocked this file". Either turn Smart App Control
off (Windows Security > App & browser control), build in WSL, or sign the builds. The core and CLI build and test in WSL
with `cargo test -p ntests-core -p ntests-cli`; the Tauri app needs a Windows build.
