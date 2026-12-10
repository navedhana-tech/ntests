# Changelog

All notable changes, newest first. Versions follow semantic versioning; Python packages write 1.0.0-rc.1 as 1.0.0rc1.

## 1.0.0-rc.1 (release candidate, waiting for the owner's agreement to the release criteria)

### Phase 7: leaving beta
- Proposed, measurable release criteria (docs/RELEASE-CRITERIA.md) and `benches/run_readiness.py`, which measures each one
  and prints a pass/fail table with its evidence.
- One version, 1.0.0-rc.1, in the agents, the backend, the app and its About box.
- Changelog, plain-language release notes, known issues, and a "Known limits" section in the user guide.

### Phase 6: ready for daily use
- A run cut short (a crash, a sleep, a killed process) is "Interrupted", not failed, and carries on from the next
  unfinished case with Resume or `ntests resume`. Checked with a real browser: killed after 3 cases, 30 more run once each.
- Smoke suites, nightly lines that end by judging the build with the release gate, a history of build verdicts, and a
  flaky-case quarantine the owner decides on.
- `setup.ps1`: one-command setup; a first-run wizard in the app; a user guide and a contributing guide.
- Lint with a broad rule set and a type check (pyright, basic mode) with 0 findings; CI lints, type-checks and runs a quick
  bench; about 1,100 lines of unused code removed.
- axe-core 4.10.3 kept locally for the accessibility auditor, with the agents' own checks as the fallback.
- A polite pace for sites somebody else runs, and a read-only run on five public practice sites. Reviewing every finding
  found ten general causes of false alarms, all fixed: a bot wall's answer taken for the site's, focus rings read mid-fade
  or before a script restyled them, XML and empty answers audited as pages, partitioned cookies and origin data that
  stopped other browsers, a refused upload taken for a missing sign-in, and two driver faults that silently found nothing.
- Fixed: `qa test` from the command line crashed before its first case (found by the type check).

### Phase 5: other browsers, phones and languages
- A compatibility tester (Chrome, Edge, Firefox, WebKit), a mobile web tester (phone and tablet) and a localization tester
  (German, right-to-left Arabic, Japanese), in the team, the gate and the client report.

### Phase 4: specialist testers
- An accessibility auditor (WCAG 2.2 A and AA), a performance analyst (Core Web Vitals and a light load), a visual reviewer
  (baselines per page and viewport, compared perceptually) and a security reviewer (passive by default; active probes only
  on a test environment the client owns).

### Phase 3: using a site as a person does
- A widget bench of twenty widgets a person uses without thinking: menus on hover and right-click, drag to reorder, tabs,
  popups, downloads, uploads, long press, frames, shadow DOM, pickers.
- The agent's own pointer, keyboard-only mode, read-back after every input, a vision model for what only a picture shows,
  and test data from outside the site: mailed codes and links, authenticator codes, CAPTCHA gaps reported.

### Phase 2: APIs and the release gate
- An API tester that tests endpoints straight on the server, and an API bench.
- A release engineer: the gate that says Go, Go with risks or No-go for a build.

### Phase 1: a platform layer
- The driver contract (docs/DRIVERS.md) with the web driver behind it, and a second, in-memory driver, so the agents are
  ready for Android, desktop and iOS drivers later. The learning agent split into explorer, executor and judge.

### Phase 0: results the owner can trust on the web
- Server-side checks of required fields, signed-out writes and reads, read-backs proved by new values, field-by-field API
  comparison, and a second planted-bug site (an office admin).

### Before the phases (October to December 2026)
- The testing agents, a learning agent that uses the model less as it gains experience, a memory of each site, flows,
  journeys, business rules, test accounts, confirmed bug reports, the desktop app and its backend, and the `ntests` CLI.
