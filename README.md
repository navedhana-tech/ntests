# ntests

AI agents that learn a website and test it end to end, the way a QA engineer would: a desktop app and a CLI over one
Rust backend, driving Python agents in a real browser.

```
apps/desktop/     The desktop app: React screens (src/) and the Tauri shell (src-tauri/)
backend/core/     The backend in Rust: projects, runs, findings, plans, reading what the agents learned
backend/cli/      The ntests command, and `ntests serve` for the screens in a browser
backend/dev/      A fake qa CLI and an example agent, for tests without a browser or a model
agents/           The Python agents: qa_agents/ (ours) and vendor/browser_use/ (the library they drive)
docs/             ARCHITECTURE.md first, then AGENT_PROTOCOL.md, agents/ and desktop/
```

How the parts connect: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and as an interactive diagram:
[docs/architecture/ntests-architecture.html](docs/architecture/ntests-architecture.html) (open it in a browser).

## First setup

Python 3.11+, Node with pnpm, Rust, and a local model server (llama-server at `http://127.0.0.1:8080/v1`; runs start
it with `agents/scripts/start_llm.ps1` when it is down).

```powershell
cd agents; pip install -e ".[dev]"; cd ..
cd apps\desktop; pnpm install; cd ..\..
.\agents\qa.cmd doctor
```

The app finds the `agents` folder next to its source by itself; Settings can point it elsewhere.

## Running

```powershell
cd apps\desktop; pnpm tauri dev                  # the desktop app
cargo run -p ntests-cli -- doctor                # the backend's CLI
.\agents\qa.cmd learn shop --url https://staging.example.com/ --allow-forms   # the agents on their own
.\agents\qa.cmd test shop --feature "sign in"
```

The screens also run in a browser against the real backend: `cargo run -p ntests-cli -- serve --allow-origin
http://localhost:1420`, then `pnpm dev` in `apps/desktop`.

To try the app without a browser or a model, set the agents folder in Settings to `backend/dev/fake-agent`.
`NTESTS_FAKE_BREAK=register` breaks matching flows from the second visit, `NTESTS_FAKE_DELAY=0.05` makes it fast.

## Tests

```powershell
cd agents; python -m pytest -q -m "not slow"     # agents, about 2.5 minutes
cargo test -p ntests-core -p ntests-cli          # backend, including real runs of the fake agents
cd apps\desktop; pnpm build                      # type-checks the screens
```

Windows Smart App Control blocks unsigned build scripts, so `cargo` fails on such a machine with "An Application
Control policy has blocked this file". Turn it off, or build in WSL: the core and CLI test there, and
`backend/dev/check-tauri.sh` type-checks the Tauri shell.

## The ntests CLI

```bash
ntests project add --name Shop --url https://staging.example.com/ --env staging [--forms]
ntests project login Shop password        # value read from stdin, kept in the OS keychain
ntests run Shop --visits 2 --headless     # the site learner; exit 2 if flows did not work, 3 if one broke
ntests run Shop --agent functional --set feature="sign in"   # the functional tester
ntests plan add Shop --name Nightly --step learning --step functional --schedule "daily 02:00"
ntests findings Shop [--json]
ntests report Shop -o report.md
```
