# Command reference

Every `qa` command and the local LLM commands, in one place.
Run them from the repository root, `E:\Research_Proects\ntests`. `qa` below means `.\agents\qa.cmd`.

Runs are headless; add `--watch` to see the browser. The browser keeps the project's last cookies and storage between runs, so a login carries over; `--fresh-browser` starts signed out. `--ask-before-risky SECONDS` asks you in the terminal before deleting, paying, publishing or changing security settings, instead of never doing them. Projects live in `workspace\projects\<name>\` (change it with the `QA_WORKSPACE` environment variable).

## Quick start

```bash
.\agents\qa.cmd doctor
```

```bash
.\agents\qa.cmd llm start
```

```bash
.\agents\qa.cmd project add hrm https://opensource-demo.orangehrmlive.com/web/index.php/auth/login --allow-forms
```

```bash
.\agents\qa.cmd project login hrm
```

```bash
.\agents\qa.cmd run hrm
```

```bash
.\agents\qa.cmd report hrm
```

## Local LLM

The agents use a local `llama-server` with Qwen3.5-4B (Q4_K_M), on `http://127.0.0.1:8080/v1`. Every `qa` command that needs the LLM starts it by itself if it is down, and waits up to 3 minutes for the model to load.

| Command | What it does |
|---|---|
| `qa llm start` | Starts the server (through `scripts\start_llm.ps1`) and waits until it answers |
| `qa llm status` | Says whether it answers |
| `qa llm stop` | Stops every `llama-server` process |

Starting it by hand, with the script's defaults (model, server, GPU `Vulkan1`, context 8192, port 8080):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_llm.ps1
```

With other settings, or with the vision model too (uses more VRAM):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_llm.ps1 -Device Vulkan0 -Context 16384 -Port 8080 -Vision
```

What the script runs:

```powershell
& "$env:USERPROFILE\.docker\bin\inference\llama-server.exe" -m "<Qwen3.5-4B-Q4_K_M.gguf>" --device Vulkan1 -ngl 99 -c 8192 -np 1 --host 127.0.0.1 --port 8080
```

The model file is at `%USERPROFILE%\.cache\huggingface\hub\models--openresearchtools--Qwen3.5-4B-GGUF\snapshots\29b57c36b0daf76cad64c109a2b42d098d0e79fa\Qwen3.5-4B-Q4_K_M.gguf`.

Checking it answers:

```bash
curl http://127.0.0.1:8080/health
```

| Environment variable | Default | Use |
|---|---|---|
| `LOCAL_LLM_BASE_URL` | `http://127.0.0.1:8080/v1` | Another server, or a hosted OpenAI-compatible API |
| `LOCAL_LLM_MODEL` | `Qwen3.5-4B-Q4_K_M.gguf` | Model name sent to the server |
| `LOCAL_LLM_API_KEY` | `not-needed` | Key for a hosted API |

A hosted model is only checked, never started.

## Projects: `qa project`

| Command | What it does |
|---|---|
| `qa project add NAME URL [--allow-forms] [--upload-file FILE] [--visits N] [--actions N]` | Adds a project. `URL` is where the agents start. `--allow-forms` lets them send forms and make test accounts (only on sites you may test). `--upload-file` can be repeated. Defaults: 2 visits, 150 actions per visit |
| `qa project login NAME [--username USER] [--clear]` | Saves the site's test login; the password is asked for and hidden. `--clear` removes it |
| `qa project edit NAME [--url URL] [--allow-forms \| --no-forms] [--upload-file FILE] [--no-upload-file FILE] [--field "phone=5550100"] [--visits N] [--actions N]` | Changes a project. `--field` gives a value for fields matching a keyword |
| `qa project list` | Lists the projects |
| `qa project show NAME` | Shows a project's settings and what is known |
| `qa project import FOLDER [--name NAME] [--url URL] [--allow-forms]` | Makes a project from a site folder the learning agent wrote before |
| `qa project remove NAME` | Moves a project to the archive (nothing is deleted) |

## Learning: `qa learn`, `qa knowledge`

| Command | What it does |
|---|---|
| `qa learn NAME [--visits N] [--actions N] [--watch]` | The learning agent learns the site. About 20 s per action, so 2 × 150 actions is about an hour |
| `qa knowledge NAME [summary\|features\|pages\|flows\|operations\|apis\|gaps\|export] [--limit N] [--out DIR]` | Shows what is known. `summary` is the default. `operations` lists each form as a tester names it (create, search, sign-in), its fields (`*` required), its request and where its result shows. `export` writes the knowledge package to `--out` (passwords masked) |
| `qa export-tests NAME [--out DIR]` | Writes the flows that worked as a Playwright project (TypeScript, `@playwright/test`), by default in the project's `playwright\` folder: each test's steps, typed values and checks (where it went, which write call answered) come from the flow's evidence in the knowledge package. A sign-in flow becomes a setup step, with the login read from `QA_LOGIN_USERNAME` and `QA_LOGIN_PASSWORD`; sign-up passwords and emails are made new each run. Flows with nothing to check, on pages that need an id, or testing bad input are listed as left out. Run with `npm install; npx playwright test` there (installed Chrome by default). |
| `qa repair-tests NAME [--out DIR] [--actions N]` | Runs the exported Playwright tests and sorts what failed. A test whose locator no longer finds its control (drift) is written to `repairs.json`; one visit of the learner replays those flows first, finds each moved control again and saves its new locator, then the tests are exported again and the repaired ones rerun. A test whose steps ran but whose result changed (another page, a different or missing write call) is reported as a likely bug and never rewritten, as is a drifted flow the learner now judges as not working. Writes the tests first if there are none, and runs `npm install` there once (Node.js needed). In the desktop app, the project's Export tests and Repair tests buttons run these two commands as the Playwright tests agent. Exit code 0 when all pass or were repaired, 1 for likely bugs, 2 when tests still fail or need `QA_LOGIN_*`. |

## Testing: `qa test`, `qa run`

| Command | What it does |
|---|---|
| `qa test NAME [--feature "sign in"] [--requirements FILE] [--no-confirm] [--watch]` | Tests the site, or one feature in your words, from what is known. Each bug is re-run in a clean browser to confirm it unless `--no-confirm`. `--requirements` is a JSON file of what fields must hold, checked as well as what the site declares: `{"Add Employee": {"First Name": {"required": true, "maxlength": 30}}}` (keys: required, maxlength, minlength, min, max, pattern) |
| `qa test NAME --learn-first [--visits N] [--actions N]` | Learns first, then tests |
| `qa test NAME --no-learning` | Never learns, even when nothing is known |
| `qa test --all` | Tests every project |
| `qa run NAME [--feature F] [--visits N] [--actions N] [--no-confirm] [--watch]` | Learns the site, then tests it |

## Results: `qa runs`, `qa report`, `qa bugs`

| Command | What it does |
|---|---|
| `qa runs NAME [--limit N]` | Lists the test runs |
| `qa report NAME [RUN] [--cases]` | Opens a run's report in the browser (default: the latest). `RUN` can be the start of its name. `--cases` opens the drafted test cases |
| `qa bugs NAME [--all]` | Lists the confirmed bugs of every run. `--all` adds the unconfirmed ones |

## Measuring the agents: `qa bench`, `qa check`, `qa doctor`

| Command | What it does |
|---|---|
| `qa bench learning [--runs 2]` | Learning agent on local sites with known answers. Results go to `..\accuracy_results.jsonl`. Use 2 or 3 runs |
| `qa bench functional` | Functional agent on a local site with planted bugs |
| `qa bench sites` | Both on Toolshop and ParaBank |
| `qa check [--quick]` | Runs the agents' own tests. `--quick` skips what opens a browser |
| `qa doctor` | Checks Python, the workspace, the LLM and that a browser starts |

Extra arguments after a `qa bench` target are passed on to the bench script.

## Tests without `qa`

All unit tests:

```bash
PYTHONPATH=.. python -m pytest -q learning_agent/tests agents/tests exploration/tests knowledge/tests
```

Lint for real errors only:

```bash
python -m ruff check --select F821,E9,F841 learning_agent agents qa_cli.py
```

## Sites the agents may send forms on

Toolshop (practicesoftwaretesting.com), ParaBank (parabank.parasoft.com), the OrangeHRM demo (opensource-demo.orangehrmlive.com) and local dev hosts. Everywhere else, add projects without `--allow-forms`.
