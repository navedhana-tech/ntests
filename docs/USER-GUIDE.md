# ntests user guide

ntests is a testing company on your computer, staffed by AI agents. Each site you test is a **client**. Your staff
learn the site the way a new QA engineer would, test it, and file **bug tickets** you decide on. Everything runs on
your machine, with a local model; nothing is sent to a hosted AI service.

## 1. Install

You need Windows 10 or 11, Python 3.11 to 3.13, Chrome or Edge, and Node.js with pnpm for the app's screens. In the
ntests folder:

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

It installs what is missing into `.venv`, builds the screens, and checks for a browser and the local model. It asks
before downloading the model (about 2.7 GB). It ends with a list of anything left to do, and is safe to run again.

Start the app with `backend\ntests-desktop.cmd`. The first screen checks each part (the agents folder, Python, a
browser, the model) and says how to fix what is missing; **Check again** re-reads them and **Start the model**
starts the local model, which takes up to 3 minutes. Runs start the model themselves when it is down.

## The screens

| Screen | What it is for |
|---|---|
| **Floor** | The office at a glance: who is working on what right now, their live screens, and what needs you |
| **Inbox** | Questions the staff are waiting on you to answer, like a risky step or a login they need |
| **Clients** | Your clients (the sites under test) and how each one is doing |
| **Bug board** | Every bug ticket across your clients, by what you decided on it |
| **Team** | Your staff: turn each on or off, and add your own |
| **Lines** | Staff working one after another, on a schedule or by hand, and each build's verdict |
| **Work orders** | Every run, live or finished, and its page |
| **Settings** | Readiness, the model, your data, and About |

## 2. Take on a client

**Take on your first client** asks for the site's address and its environment: local, staging or production. On a
production site the staff never load it heavily or probe it for security holes, and send forms only if you allow it.

If the site needs a login, add it under the client's **Brief**. Logins are kept in Windows' own credential store and
reach the staff only while they work; they are never written to a file or a log.

## 3. Your staff

| Staff member | What they do |
|---|---|
| Site analyst | Learns the site: what each page is for, what its forms take, which journeys work. Each visit builds on the last |
| Functional tester | Tests what was learned: journeys, features, form rules, who may reach what. Confirms each bug by running it again in a clean browser |
| API tester | Tests the site's own API: contracts, types, required fields, one account reading another's data |
| Playwright test writer | Writes what was learned as Playwright tests your developers can keep, and repairs them when the site changes |
| Accessibility auditor | WCAG 2.2 A and AA on each kind of page |
| Performance analyst | Core Web Vitals, and how the site holds up under light load on a test environment |
| Visual reviewer | Keeps a picture of each page per screen size and flags what changed |
| Security reviewer | Headers, cookies, secrets in pages, error pages; probes only on a test environment when you allow it |
| Compatibility tester | Runs the main journeys in Chrome, Firefox, Safari's engine and Edge |
| Mobile web tester | Phones and tablets: content wider than the screen, small tap targets, tiny text |
| Localization tester | Other languages: missing translations, cut-off text, right-to-left layout, dates and numbers |

Turn staff on or off under **Team**. Give work in plain words to the **Project manager**, who drafts a test plan from
your requirements and staffs it once you sign it off.

## 4. Work orders

A **work order** is one staff member's run. Its page shows what they are doing as they do it, their screen, and what
they found. You can send them a hint while they work, and answer when they ask before a risky step (only with "Ask me
before risky actions" on).

**Stop** ends a work order and keeps what was done. If a work order is stopped, the computer sleeps or crashes, or
the model server goes away, it shows as **Interrupted**: press **Resume where it stopped**. A tester carries on from
the first case it had not finished; the Site analyst carries on with the visits it had left. From a terminal:
`ntests resume <run id>`.

## 5. Bug tickets

Each ticket says what was done, what was expected, what happened instead, with the steps, evidence and screenshots.
Decide on each: **a bug**, **not a bug** (the staff learn from it: a refused input becomes accepted on purpose, a
change becomes intended), or **fixed** (checked first on the next visit; a fix that did not hold reopens the ticket).

## 6. Lines, suites and nightly runs

A **line** is staff working one after another, like the Site analyst then the Functional tester. Start it by hand, on
a schedule (every hour, every day or weekdays at a time you pick, while ntests is open, in the tray too), or from CI.

- **Suites.** The Functional tester runs every case (full), or with **Smoke suite only** just the main journeys seen
  working, at most 15 cases, which takes minutes. A requirement's own suite is the **Feature** option in its words.
- **Judge the build when the line ends.** The release gate then gives its verdict on what the line ran, and keeps it in
  the **Builds** list under **Lines**.

## 7. The release gate

For a build, the gate says **Go**, **Go with risks** or **No-go**, with its reasons:

- No-go: a P0 requirement or case not passed; a confirmed high or critical bug; a new regression since the last
  passing build; a flaky rate of 5% or more; nothing tested.
- Go with risks: medium bugs, accessibility, speed, visual, mobile and language problems, and flaky cases under 5%.

`ntests gate <client> --build <id> --junit gate.xml` gives the verdict in CI; it exits 3 on No-go.

**Flaky cases.** A case that failed and then passed on its clean re-run is flaky. Each one is listed under
**Lines > Flaky cases** for you to decide: **Quarantine** (it shows as a risk and stops no release, until you decide
otherwise) or **Keep counting it**. From a terminal: `ntests quarantine <client>`.

## 8. Reports

**Report** on a client writes what was tested, the requirements covered, each staff member's results, the browsers
matrix, open tickets and the gate's latest verdict, ready to send.

## 9. Your data

Everything is in your user data folder `ntests` (Settings shows where): the app's records, what each client's staff
learned, run logs and screenshots. **Export** saves your clients for a teammate, without logins. Old run logs can be
cleaned under Settings; the runs stay in the history.

## Known limits

- **No CAPTCHA solving.** A page guarded by a CAPTCHA is reported as a coverage gap; ask the site's team for a test key or
  a switch that turns it off in the test environment.
- **Forms are off by default on sites you don't own.** On a production site, or someone else's, the staff send no forms,
  make no accounts and type no logins unless you allow it for that client. Fewer functional cases run there.
  You can allow forms but not test accounts (`qa project edit <name> --no-accounts`): the staff then type no password,
  so they sign up for nothing and sign in only with a login you saved yourself.
- **On a test or demo site, let the staff sign in.** Allow forms and keep test accounts on (the default:
  `qa project edit <name> --allow-forms --accounts`). The staff then sign up made-up accounts, sign in with the demo login
  a site shows on its page (like "Username: standard_user, Password: secret_sauce"), and test past the sign-in. Turn it on
  only for a site you may test this way. CAPTCHAs, attacks, real personal data and deleting others' records stay off.
- **Load and active security tests run only on a test environment you own**, and only when you allow them. Everywhere
  else the performance and security checks are passive.
- **Bot protection can turn the staff away.** A site behind a bot wall (such as Cloudflare's challenge) may refuse the
  agents; such cases show as blocked with the reason, not as bugs. Allow the test machine's address to test past it.
- **Results depend on the local model.** A small model on a slow computer learns a site more slowly and may miss a
  journey on a first visit; later visits catch up. Every bug is confirmed by running it again before it is reported.
- **Websites only, for now.** Android, desktop and iOS apps are planned; the agents already work through a driver
  contract (docs/DRIVERS.md) so those drivers can be added without changing the testers.

## When something goes wrong

- **The team needs setting up**: open the first screen or Settings; each check says what to do.
- **The model does not answer**: Settings > Start the model, or check the model server's address.
- **A work order says it may be stuck**: it has been silent for a minute. Stop and resume it.
- **For a bug report about ntests itself**: `ntests diagnostics` gives versions, settings and recent runs, without
  login values.
