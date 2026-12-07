# Plan: the backend in Python, the desktop shell in pywebview

## Why

Windows Smart App Control blocks every program built on the machine, and a Rust build is made of them (each crate's
`build-script-build`, proc-macro DLLs, the app itself). With it on, `pnpm tauri dev` and `cargo` can't run at all;
Slint and every other compiled framework stop at the same place. pywebview runs on `python.exe` and PyPI wheels, which
Windows trusts, and shows the screens in Edge WebView2, the engine Tauri uses: tested on this machine, it opened
`apps/desktop/dist` with nothing compiled.

So the Rust backend (`backend/core`, `backend/cli`, `apps/desktop/src-tauri`, about 5,300 lines with tests) becomes a
Python package, and the screens stay as they are.

## What stays

- **The screens** (`apps/desktop/src`, React + Vite): unchanged but for one small bridge (step 4). They already run
  against a backend over HTTP (`ntests serve` mode); the Python backend answers the same commands.
- **The data**: same folder (`NTESTS_HOME`, else `%APPDATA%\ntests`), same `app.db` schema, same project folders and run
  logs. Projects, runs, plans and findings made by the Rust app open in the Python one, and back.
- **The agents** (`agents/`) and the protocol between them and the backend (docs/AGENT_PROTOCOL*.md).
- **The command line**: `ntests ...` keeps its commands and output, now `python -m ntests` (a `ntests.cmd` beside `qa.cmd`).

## Shape

```
backend/ntests/            Python package `ntests` (replaces backend/core and backend/cli)
  models.py   paths.py   store.py        (dataclasses, folders, SQLite: models.rs, paths.rs, store.rs)
  events.py   runner.py  agents.py       (reading agents' output, starting and stopping runs)
  plans.py    findings.py knowledge.py   report.py  health.py  housekeeping.py  secrets.py
  api.py                                 (the 44 commands the screens call, one function each: api.rs + commands.rs)
  server.py                              (POST /api/<command>, GET /api/events as server-sent events, and the screens' files)
  desktop.py                             (pywebview window, tray, close guard, notifications: src-tauri/lib.rs)
  cli.py      __main__.py                (ntests doctor/project/run/plan/... : backend/cli/main.rs)
  tests/                                 (ported from the Rust tests)
```

Standard library only for the backend itself: `sqlite3`, `subprocess`, `threading`, `json`, `re`, `http.server`
(`ThreadingHTTPServer`). Desktop-only packages, all pure Python or trusted wheels:

| Need | Rust today | Python |
| :--- | :--- | :--- |
| Window, WebView2 | tauri, wry | `pywebview` (tested here) |
| Login values in the OS keychain | `keyring` crate | `keyring` (Windows Credential Manager too; step 1 checks it reads the Rust app's entries, or moves them once) |
| Tray icon and menu | tauri tray | `pystray` + `Pillow` |
| Desktop notifications | tauri-plugin-notification | `winotify` on Windows; the in-app notification list stays the source |
| Save/open file dialogs, open folder | tauri dialog and opener plugins | pywebview's dialogs, `os.startfile` |
| Single instance, window size and place | tauri plugins | a lock file plus the server's port; size kept in `settings` |

## How the screens reach it

The desktop app starts `server.py` on a free 127.0.0.1 port with a fresh token, then opens a pywebview window at that
address: the screens and the API come from one origin, so no CORS. `client.ts` already speaks this HTTP API; it only
needs to take the token from the page instead of a link. The few desktop-only actions (save/open dialogs, show a folder,
hide to tray, the close-while-running question) go through `window.pywebview.api`, as a third branch next to the
Tauri and browser ones in `client.ts`, `Shell.tsx` and `util.ts`.

## Steps

Each step ends with its tests passing and a commit; the Rust code stays until step 6, so the two can be compared.

1. **Data layer**: `models`, `paths`, `store`, `secrets`. Tests: the store tests, plus opening an `app.db` the Rust app
   wrote (old schema included, as `store.rs` migrates it).
   *Done*: `backend/ntests` (run `python -m pytest ntests/tests` in `backend/`); it opens the Rust app's own `app.db`, and
   reads and writes logins where the Rust app kept them (Windows: a generic credential named `<project>:<keyword>.ntests`).
2. **Reading what agents did**: `events` (the protocol v1 and v2 lines and the learner's text, with its regexes),
   `knowledge`, `findings`, `report`. Tests: the Rust ones for each, run on the same log and package fixtures.
   *Done*: on 16 knowledge packages from real learner runs, Python and the Rust `ntests serve` gave the same answers
   to `understanding`, `list_findings`, `report_markdown`, `agent_report` and `observations` (80 of 80).
3. **Running agents**: `agents`, `health`, `runner` (start, follow stdout and stderr, heartbeats and silence, approvals
   on stdin, stop with the whole process tree, recover after a crash), `plans` with the scheduler, `housekeeping`.
   Tests: `backend/core/tests/runner.rs` ported, with its fake agent.
   *Done*: the runner test passes against the fake learner, tester and example agent (runs, stop, groups, plans).
4. **The API and server**: `api.py` with all 44 commands, `server.py` (token, server-sent events), the `client.ts`
   bridge. Check: the screens in a browser against it, every page, a real learner run end to end.
   *Done*: every screen checked in a browser against `python -m ntests serve`; a run started from the screens streamed
   live and stopped. A real learner run through `python -m ntests run` got the agent's hello, its visit and heartbeats
   over protocol 2; the local model was too slow for it to finish a page within the 15 minutes given.
5. **Desktop and CLI**: `desktop.py` (window, tray, close guard, notifications, single instance) and `cli.py`.
   Check: open the app, start, watch and stop a run, quit with runs going; `ntests doctor`, `ntests run`.
   *Done*: `python -m ntests.desktop` (or `backend\ntests-desktop.cmd`) opens the built screens from its own backend;
   closing it with a run going keeps the window open and asks, closing with none quits and keeps the window's place.
6. **Switch over**: parity check (the Python and the Rust `ntests` answer the same read commands with the same JSON on
   one data folder, run in WSL where Rust builds), then remove `backend/core`, `backend/cli`, `apps/desktop/src-tauri`
   and the Rust workspace; update README, ARCHITECTURE and the architecture diagram.
   *Done*: on one data folder of 18 projects, the Rust `ntests serve` (in WSL) and the Python one gave the same JSON to
   151 of 153 read requests (every read command, and errors for a wrong id, type or command); the other two differ only
   in the OS name and the agents folder's path. The Rust and Tauri code is removed; CI runs `pytest` for the backend.

## Running and shipping

- **Develop**: `pnpm dev` (Vite, live reload) and `python -m ntests.desktop --dev` (window on the Vite address).
  Nothing is compiled, so Smart App Control has nothing to block.
- **Ship**: Python's embeddable package from python.org (signed), the `ntests` and `qa_agents` packages and the built
  screens, started by a shortcut to `pythonw.exe -m ntests.desktop`: no new `.exe`, so nothing for Smart App Control
  to refuse. A single-file installer (PyInstaller and the like) would make a new unsigned `.exe` and needs code
  signing, as a Tauri build would.

## Costs and risks

- About 5,300 lines to port; the backend is mostly SQLite, files and child processes, which Python's standard library
  covers, and every part has Rust tests to port as its specification.
- Slower start (Python loads in about a second) and a larger download than Tauri's ~10 MB (the embeddable Python is
  about 15 MB); memory is close, as both use WebView2.
- Killing an agent's whole process tree on Windows needs `taskkill /T` (as `runner.rs` does) or `psutil`, already an
  agents dependency.
- The `ntests` command loses being a single binary for CI: it becomes `pip install` plus `python -m ntests`, like `qa`.
