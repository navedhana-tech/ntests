# Demo: learn OrangeHRM, then test one feature, with `qa`

Every command runs in PowerShell, from the `browser_use` folder (`.\qa` is short for `python qa_cli.py`):

```powershell
cd E:\Research_Proects\browser-kernal\browser_use
.\qa --help
```

A **project** is one website. It keeps the site's address, whether forms are allowed, its test login, everything learned
and every test run, in `..\qa_workspace\<project>\`. Runs are headless; add `--watch` to show the browser (good for the
demo audience).

## 0. Before the demo

```powershell
.\qa doctor          # Python, browser, local LLM, projects
.\qa llm start       # the local LLM (the other commands also start it when needed)
```

## 1. Make the project (once)

```powershell
.\qa project add orangehrm "https://opensource-demo.orangehrmlive.com/web/index.php/auth/login" --allow-forms
.\qa project login orangehrm      # asks: username Admin, password admin123 (not shown as you type)
.\qa project show orangehrm
```

The login stays on this machine; the agents type it and hide it from the LLM, the logs and the reports. Deleting
anything, and changing or resetting a password, is always refused on a real site.

(Already made here: `orangehrm` and `toolshop` were imported from what was learned before. `.\qa project list` shows them.)

## 2. Learning agent

```powershell
.\qa learn orangehrm --watch                 # 2 visits of 40 actions, about 20 minutes
.\qa learn orangehrm --visits 1 --actions 15 --watch   # a short one for a live demo
```

It signs in, opens each module (Admin, PIM, Leave, Time, Recruitment, My Info, Performance, Directory, Claim, Buzz) and
tries what it finds. The second visit uses far fewer LLM calls: it reuses what the first learned.

## 3. What it knows

```powershell
.\qa knowledge orangehrm             # summary: pages, flows, API endpoints, components, claims
.\qa knowledge orangehrm features    # the features there are test cases for
.\qa knowledge orangehrm apis        # the site's API calls (shapes only)
.\qa knowledge orangehrm flows       # what it can do on each page, and what happened
.\qa knowledge orangehrm gaps        # what it has not learned yet
```

The full package is in `..\qa_workspace\orangehrm\website_knowledge\`, and a plain-words summary in `site_knowledge.md`.

## 4. Functional agent: test one feature

```powershell
.\qa test orangehrm --feature pim --watch
```

It drafts test cases from what was learned, signs in the way the learning agent did, runs each case in a clean browser,
judges it (passed, failed, blocked, not run, inconclusive) and re-runs each failure in a clean browser to confirm it.
`pim` is 39 cases, about 15 minutes; `claim` or `performance` are 3 cases, about 2 minutes.

Result on 2026-11-06: 39 cases, 36 passed, 3 inconclusive (a tab or page already shown, so nothing should change), 0 bugs.

```powershell
.\qa run orangehrm --feature claim   # learn first, then test, in one go
.\qa test --all                      # every project
```

## 5. Reports

```powershell
.\qa runs orangehrm                  # every run: feature, cases, result
.\qa report orangehrm                # opens the latest report.html: cases, results, evidence, bugs
.\qa report orangehrm --cases        # opens the drafted test cases (ISO 29119-3 style)
.\qa bugs orangehrm                  # confirmed bugs across runs, with their report files
```

Each run's folder (`..\qa_workspace\orangehrm\test_runs\<time>-<feature>\`) holds `test_cases.html`, `report.html`,
`bugs\BUG-*.md` (steps, expected, actual, console and network, screenshot), `results.json` and the knowledge it used.

## 6. Also worth showing

```powershell
.\qa bench functional     # does it find real bugs? 7 bugs planted in a local site; it must find them with no false alarms
.\qa bench learning       # learning accuracy on local sites with known answers
.\qa check --quick        # the agents' own tests
```

## Honest limits to mention

- Adding an employee does not finish: the form has an optional photo upload. Give the agent a file to use with
  `.\qa project edit orangehrm --upload-file C:\path\photo.png`.
- Two visits try a small share of what the site offers (about 11 of 210 possible flows); more visits go deeper.
- Business rules written by the LLM can be wrong; they are kept as unverified claims, not facts.
- The demo site is shared and reset by its owner, so its data changes between runs.
