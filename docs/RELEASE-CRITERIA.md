# Release criteria: leaving beta

**Status: proposed, waiting for the owner's agreement.** Nothing here is final until the owner agrees it; then saying
"general release" turns 1.0.0-rc.1 into 1.0.0.

Every criterion is measured, not judged: `python benches/run_readiness.py` (from `agents/`) checks each one and prints a
pass/fail table with the evidence behind each line. A criterion it cannot measure by itself says so and where to look.

Scope of 1.0: testing websites in a browser. Android, desktop and iOS apps come after, on the same driver contract
(docs/DRIVERS.md).

## 1. Every kind of testing finds what it should, and nothing else

Each kind has an agent and a bench: a local site with faults planted on purpose. The **last 3 rounds** of each bench, run on
this release's code (the repository's own `workspace/`), must all be at the bar, with **0 false alarms in every round**.

| Kind of testing | Bench | Bar per round |
|---|---|---|
| Functional, site learned over visits | `run_functional_bench.py --site chain` / `--site admin` | 7 of 7 / 5 of 5 |
| Functional, first visit only | same, `--first-visit` (chain with `--requirements`) | 6 of 7 / 5 of 5 |
| API | `run_api_bench.py --site chain` / `--site admin` | 4 of 4 / 4 of 4 |
| Interaction (menus, drag, uploads, frames, dialogs...) | `run_interaction_bench.py` | 16 of 17 |
| Keyboard only | `run_interaction_bench.py --keyboard-only` | every mouse-only widget reported, nothing else |
| Accessibility (WCAG 2.2 A and AA) | `run_specialist_bench.py` | 3 of 3 |
| Performance (Core Web Vitals) | same | 2 of 2 |
| Visual regression | same | 2 of 2 |
| Security, passive | same | 6 of 6 |
| Compatibility (Chrome, Edge, Firefox, WebKit) | `run_reach_bench.py` | 1 of 1 |
| Mobile web (phone, tablet) | same | 2 of 2 |
| Localization (German, Arabic, Japanese) | same | 3 of 3 |

Why below 100% in two places: a first visit sees a site once, and one planted fault (a sign-in that drops the user) needs
a case the first visit does not always make; one widget fault (a reordered list not kept) is seen by a person only after a
reload the agents do not always make. Both are reported as coverage, never as passes.

## 2. Real sites: under 2% false alarms

On public practice sites (OrangeHRM demo, Practice Software Testing and its bug-injected copy, ParaBank, Sauce Demo,
The Internet, Restful Booker Platform), run by `run_real_sites.py --forms`: forms on with made-up values, but no test
accounts, no load and no active probes. Every confirmed finding of the latest full run is reviewed as **real**, **demo
quirk** (true, but on purpose for a practice site) or **false alarm**, in `review.json` beside that run's reports. False alarms
must be **under 2%** of confirmed findings, and every finding must have a verdict.

## 3. It keeps going when things go wrong

- **Resume after a crash:** `run_resume_check.py` (a real browser and the local model) kills a test run once some cases are
  saved, resumes it, and passes only if the saved cases are not run again and every case ends with one result. The latest
  check must pass.
- **Setup from a fresh clone:** `setup.ps1 -NoPrompt` in a fresh clone, online, ends with every readiness line `ok`
  (Agents, Python, Browser, Model) and the app's screens built. The latest check must pass.

## 4. The code is in order

- Lint (`ruff check .`) and the type check (`pyright -p pyrightconfig.json`): no findings.
- Every test passes: `agents` (fast tests) and `backend`.
- No open high or critical issue in ntests itself (docs/KNOWN-ISSUES.md).
- One version everywhere (agents, backend, app, About box) and a tag for it.

## 5. People can use it without us

- The user guide covers every screen the app's navigation offers, and the limits of the product (docs/USER-GUIDE.md,
  "Known limits").
- The changelog and release notes say what this release is, in plain language.
