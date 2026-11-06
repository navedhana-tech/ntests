# Demo: learn OrangeHRM, then test one feature

Every command runs in PowerShell, from the `browser_use` folder:

```powershell
cd E:\Research_Proects\browser-kernal\browser_use
```

## 0. Before the demo (once)

The local LLM starts by itself when a command needs it. To start it early, and see that it is up:

```powershell
.\scripts\start_llm.ps1
```

The login stays out of every file: the profile `site_profiles\orangehrm.json` names two environment variables, and the
agents read the login from them. Set them in the terminal you demo from:

```powershell
$env:ORANGEHRM_USERNAME = "Admin"
$env:ORANGEHRM_PASSWORD = "admin123"
```

The demo site is approved for forms. Deleting anything, and changing or resetting a password, is always refused.

## 1. Learning agent: learn the site

```powershell
python run_learning_agent.py "https://opensource-demo.orangehrmlive.com/web/index.php/auth/login" --allow-forms --profile site_profiles\orangehrm.json --runs 2
```

A browser opens and you watch it: it signs in, opens each module (Admin, PIM, Leave, Time, Recruitment, My Info,
Performance, Directory, Claim, Buzz), and tries what it finds. Each visit is about 40 actions; 2 visits take about 20
minutes. The second visit uses far fewer LLM calls, because it reuses what the first learned.

To start from nothing, as for a new site, give it a fresh folder:

```powershell
python run_learning_agent.py "https://opensource-demo.orangehrmlive.com/web/index.php/auth/login" --allow-forms --profile site_profiles\orangehrm.json --runs 2 --workspace ..\demo_workspace
```

(Then add `--workspace ..\demo_workspace` to the functional command too.)

### What it writes (in `..\learning_agent_workspace\opensource-demo.orangehrmlive.com\`)

| File | What it shows |
| :--- | :--- |
| `site_knowledge.md` | What it understood, in plain words: pages, what works, lists, journeys, business rules |
| `website_knowledge\` | The knowledge package other agents read: pages, routes, components, flows, API catalog, claims with evidence |
| `llm_prompts.md` | Every prompt sent to the LLM, and its answer |
| `site_memory.db` | Everything learned, for the next visit |

```powershell
notepad ..\learning_agent_workspace\opensource-demo.orangehrmlive.com\site_knowledge.md
explorer ..\learning_agent_workspace\opensource-demo.orangehrmlive.com\website_knowledge
```

Good files to open in `website_knowledge`: `application_data\api_catalog.json` (the site's API calls, shapes only),
`components\widgets.json` (lists, tabs, pagers), `behaviour\flows.json` (what it can do on each page),
`intelligence\claims.json` (each claim: observed, inferred or unverified, with its evidence).

## 2. Functional agent: test one feature

```powershell
python run_functional_tests.py "https://opensource-demo.orangehrmlive.com/web/index.php/auth/login" --feature "PIM" --profile site_profiles\orangehrm.json --no-learning
```

It drafts test cases from what was learned, signs in the way the learning agent did, runs each case in a clean browser,
judges it (passed, failed, blocked, not run, inconclusive), and re-runs each failure in a clean browser to confirm it.
About 39 cases, 15 minutes. Add `--headless` to run without windows.

Result on 2026-11-06: 39 cases, 36 passed, 3 inconclusive (a tab or page already shown, so nothing should change), 0 bugs.
The 12 PIM pages load after signing in, the 20 tabs of an employee's details each show their own content, the employee
list's pages change the list, and editing an address and opening Add Employee work.

Other features it knows: `--feature "claim"`, `--feature "performance"`, `--feature "employee"`. Leave out `--feature`
to test everything known. Leave out `--no-learning` and it learns first when the feature isn't known yet.

Exit code: 0 no confirmed bugs, 1 confirmed bugs, 2 could not test.

### Reports (in `..\learning_agent_workspace\opensource-demo.orangehrmlive.com\test_runs\<time>\`)

| File | What it shows |
| :--- | :--- |
| `test_cases.html` | The cases drafted, before anything ran: why each exists and what it expects (ISO 29119-3 style) |
| `report.html` | The same cases with results and evidence, and the bugs |
| `bugs\BUG-*.md` | One file per bug: steps to reproduce, expected, actual, console and network, screenshot |
| `results.json` | Every result, for other tools |
| `knowledge\` | The knowledge the run used, frozen when it started |

Open the newest report:

```powershell
$run = Get-ChildItem ..\learning_agent_workspace\opensource-demo.orangehrmlive.com\test_runs | Sort-Object Name | Select-Object -Last 1
Start-Process "$($run.FullName)\test_cases.html"
Start-Process "$($run.FullName)\report.html"
```

## 3. Also worth showing

**Does it find real bugs?** OrangeHRM may have none to find, so show the benchmark: the agent learns a local site, 7 bugs
are planted, and it has to find them without false alarms. Runs on your machine only, about 15 minutes:

```powershell
python run_functional_bench.py --runs 2 --headless
```

**Export the knowledge package again** (for another agent or tool):

```powershell
python export_knowledge.py ..\learning_agent_workspace\opensource-demo.orangehrmlive.com
```

**All tests** (about 2 minutes):

```powershell
$env:PYTHONPATH = ".."; python -m pytest -q learning_agent/tests agents/tests exploration/tests knowledge/tests
```

## Honest limits to mention

- Adding an employee does not finish: the form has an optional photo upload, and uploads are off unless a file is given
  with `--upload-file`.
- Two visits try a small share of what the site offers (about 12 of 190 possible flows); more visits go deeper.
- Business rules written by the LLM can be wrong; they are kept as unverified claims, not facts.
- The demo site is shared and reset by its owner, so its data changes between runs.
