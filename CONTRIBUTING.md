# Working on ntests

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) first, then [docs/DRIVERS.md](docs/DRIVERS.md) before touching
anything that drives a browser.

## Set up

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1 -Dev
```

## Before every commit

All four must pass; CI runs the same (`.github/workflows/ci.yml`).

```powershell
ruff check .                                                     # lint: rules and their reasons in ruff.toml
cd agents;  $env:PYTHONPATH = ".;benches"; python -m pytest -q -m "not slow"; cd ..
cd backend; python -m pytest -q; cd ..
cd apps\desktop; pnpm build; cd ..\..                            # type-checks the screens, then builds them
```

CI also type-checks the Python with pyright in basic mode (`pyrightconfig.json`; `python -m pyright -p pyrightconfig.json`
locally, installed with the dev extras). It reports 0 errors: keep it there. Fix what it finds; silence a single line with a
reason only when the checker is wrong. Tests are left out, as their fakes stand in for drivers by shape, and the learning
agent's parts (judge, explorer, executor) don't check attributes, which live on the whole agent.

Changes to how the agents find, judge or report things also run the benches in `agents/benches` (local sites with
answer keys) and keep each at its bar: every planted bug found that was found before, and no false alarm.

## The rules of the code

- **Platforms.** Only `agents/qa_agents/drivers/web*.py` knows it is a web browser. Agents, specialists and the
  backend speak the driver contract (`drivers/base.py`), so Android, iOS and desktop drivers can come later without
  touching them. A new thing a driver must do goes in `base.py` with an answer that is right for a platform without
  it, and in the table in DRIVERS.md.
- **General fixes.** A fix is for every site, never keyed to a bench site, a page name or a word on one site.
- **Every new behaviour has a test** that fails without it: a unit test, or a planted fault on a local test site.
- **The safety gate decides** what the browser may do (`exploration/safety.py`). Never route around it.
- **Nothing hosted.** The agents use the local model; no hosted model is configured by default.
- **Secrets** stay in the OS keychain and reach an agent only through its environment; never in a file or a log.
- **Vendored code** (`agents/vendor`) is others' files kept locally, like axe-core: not ours to change, and not linted.
  Code copied from another project keeps its licence notice beside it (`llm/schema.py`, `browser_actions_kinds.py`).
- Plain words in what people read: the app talks about clients, staff and tickets, not runs and processes.

## Commits

One change per commit, with a message that says what changed and why. Run the checks above first.
