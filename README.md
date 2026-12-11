# ntests

AI agents that learn a website and test it end to end, the way a QA engineer would: a desktop app and a CLI over one
Python backend, driving Python agents in a real browser. Nothing is compiled, so it runs with Windows Smart App Control on.

```
apps/desktop/     The screens: React + Vite (src/), built to dist/
backend/ntests/   The backend in Python: projects, runs, findings, plans, reading what the agents learned; the
                  ntests command (cli.py), its HTTP server (server.py) and the desktop window (desktop.py, pywebview)
backend/dev/      A fake qa CLI and an example agent, for tests without a browser or a model
agents/           The Python agents: qa_agents/ (ours) and vendor/browser_use/ (the library they drive)
docs/             ARCHITECTURE.md first, then AGENT_PROTOCOL.md, agents/ and desktop/
```

How the parts connect: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and as an interactive diagram:
[docs/architecture/ntests-architecture.html](docs/architecture/ntests-architecture.html) (open it in a browser).

## First setup

Python 3.11 to 3.13, Node with pnpm (for the screens), Chrome or Edge, and a local model server (llama-server at
`http://127.0.0.1:8080/v1`; runs start it with `agents\scripts\start_llm.ps1` when it is down). One command does the
rest, and can be run again at any time:

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1          # add -Dev for pytest and ruff
```

It makes `.venv` with the agents and the backend, builds the screens, checks for a browser and the model file (asking
before the 2.7 GB download), and ends with `ntests doctor`. The app's first screen then walks through what is left.
The full guide for people using ntests: [docs/USER-GUIDE.md](docs/USER-GUIDE.md).

## Running

```powershell
.\backend\ntests-desktop.cmd                     # the desktop app, on the built screens
.\backend\ntests.cmd doctor                      # the backend's CLI (python -m ntests in backend/)
.\agents\qa.cmd learn shop --url https://staging.example.com/ --allow-forms   # the agents on their own
.\agents\qa.cmd test shop --feature "sign in"
```

The commands use `.venv` when `setup.ps1` made one. To work on the screens with live reload: `pnpm dev` in
`apps/desktop`, then `pnpm desktop` there (the desktop window on the Vite address; `python -m ntests.desktop --dev`
from `backend/`). Or in a browser: `.\backend\ntests.cmd serve --allow-origin http://localhost:1420` and open the link
it prints.

To try the app without a browser or a model, set the agents folder in Settings to `backend/dev/fake-agent`.
`NTESTS_FAKE_BREAK=register` breaks matching flows from the second visit, `NTESTS_FAKE_DELAY=0.05` makes it fast.

## Tests

```powershell
cd agents; python -m pytest -q -m "not slow"     # agents, about 2.5 minutes
cd backend; python -m pytest ntests/tests       # backend, including real runs of the fake agents
cd apps\desktop; pnpm build                      # type-checks the screens
```

## The ntests CLI

`backend\ntests.cmd`, or `python -m ntests` with `backend` on `PYTHONPATH`.

```bash
ntests project add --name Shop --url https://staging.example.com/ --env staging [--forms]
ntests project login Shop password        # value read from stdin, kept in the OS keychain
ntests run Shop --visits 2 --headless     # the site learner; exit 2 if flows did not work, 3 if one broke
ntests run Shop --agent functional --set feature="sign in"   # the functional tester
ntests plan add Shop --name Nightly --step learning --step functional --schedule "daily 02:00" --suite smoke --gate
ntests resume <run id>                    # carry on a run that was stopped, cut short or failed
ntests gate Shop --build 1.4.2 --junit gate.xml   # Go, Go with risks or No-go; exit 3 on No-go
ntests quarantine Shop [<case id> quarantined|kept]   # flaky cases and your decision on each
ntests findings Shop [--json]
ntests report Shop -o report.md
```

Working on ntests itself: [CONTRIBUTING.md](CONTRIBUTING.md).
