# Screenshots

Taken on 2026-11-03 in a browser at the app's window size, with the real Rust backend (`ntests serve`) and the
stand-in agent in `dev/fake-agent`. Toolshop's data is a copy of a real agent run; Demo shop was made by the stand-in.

| File | What it shows |
| :--- | :--- |
| 01-projects.jpg | Projects home: each site with pages, flows that work, broken, findings, last run |
| 02-overview-changes.jpg | A project's overview, led by what changed on the last visit: a regression and a fix |
| 03-findings.jpg | Findings with evidence, how to confirm each, and triage; the regression first |
| 04-flows-history.jpg | Flows with their result on every visit, and one opened: steps, result, state in plain words |
| 05-journeys.jpg | Journeys the agents proved end to end, and those the model expects |
| 06-what-it-learned.jpg | Every result with the model's reading of it |
| 07-run-dialog.jpg | Starting a run: visits, actions, browser, forms, screenshots, time estimate |
| 08-live-run.jpg | A run as it happens: what it does now, counts, and the timeline |
| 09-run-finished-notifications.jpg | A finished run, and the notification center with a regression |
| 10-command-palette.jpg | Ctrl+K: jump to any project, screen or action |
| 11-new-project-light.jpg | New project, light theme; a bare host became https:// |
| 12-settings-light.jpg | Settings: readiness, agents folder, model, run defaults |
| 13-settings-share-data-about.jpg | Share projects, data use and cleanup, About and diagnostics |
| 14-runs.jpg | Every run with status, length and result |
| 15-agents.jpg | Agents: the built-in site learner, an added agent, and a folder whose agent.json can't be read |
| 16-run-dialog-agents.jpg | Run dialog: pick the agents to run together |
| 17-run-dialog-agent-options.jpg | An added agent's options, drawn from its agent.json |
| 18-run-lanes.jpg | Two agents run at once, one lane each; the checker's findings by severity |
| 19-findings-by-agent.jpg | Findings filtered to one agent, each tagged with who found it |
| 20-runs-by-agent.jpg | Run history with the agent of each run |
| 21-plans.jpg | Saved test plans: steps in order, schedule, last start, Run now |
| 22-plan-editor.jpg | Plan editor: each step's agent and options, reorder, schedule |
| 23-plan-run-steps.jpg | A scheduled plan running: step 1 live, step 2 waiting |
| 24-team.jpg | Team (phase 1 of the factory redesign): staff by role, status lights, experience per client, open roles |
| 25-bug-tickets.jpg | A client's bug tickets: number, who filed it, status, evidence and your decision |
| 26-work-order-dialog.jpg | New work order: who works on it, by role, and the Site analyst's instructions |
| 27-work-order-ask.jpg | A work order as a conversation (phase 2): the Site analyst asks for your OK, answered inline |
| 28-work-order-conversation.jpg | A finished work order: flow cards, bug tickets filed in the thread, the brief and progress beside it |
| 29-job-everyone.jpg | A job's Everyone tab: the Site analyst's and the Functional tester's threads as one conversation |
| 30-floor.jpg | The Floor (phase 3), the new home: what needs you first, with an approval answered right there; the staff's lights and latest words; today and coming up |
| 31-inbox.jpg | The Inbox: everything waiting on you by client, then what happened lately (the bell's old list) |
| 32-lines.jpg | Lines (phase 4): a running line drawn as stations, the Site analyst working and the Functional tester waiting in line |
| 33-bug-board.jpg | The bug board: New, Not a bug and Fixed, every client's tickets, moved by dragging or by pressing 1, 2, 3 |
| 34-coverage.jpg | A client's Coverage: each kind of testing, what's done, and who could do what's missing |
| 35-clients-coverage.jpg | Clients, each with a coverage strip: discovery, functional, automation |
| 36-workorder-hint.jpg | Talking back (phase 5): your hint in the thread as "You", the agent's "Noted", the composer, and "On their screen" (fake agent) |
| 37-real-run-hint-and-screen.jpg | A real run on the demo shop: "Look at the privacy policy page", and the analyst's next step is the privacy page, shown on their screen |
| 38-requirements-plan.jpg | The Project manager (phase 6): requirements read into a test plan, with its two questions before sign off |
| 39-signed-off-line.jpg | After Sign off: the plan's line starts, Site analyst working, Functional tester and Automation engineer waiting in line |
| 40-team-project-manager.jpg | Team, with the Project manager first |
| 41-manager-focus-hint.jpg | Assigning (phase 7): the Project manager's focus at the top of the Site analyst's thread, and the analyst saying it back (fake agent) |
| 42-requirements-reported-back.jpg | Following up (phase 7): the Project manager reports back; R1 failed, re-tested once without asking, with its work order and ticket (fake agent) |
| 43-real-job-reported-back.jpg | A real job on the demo shop (local Qwen 4B, real Chrome): sorting and search not reached at first, mapped by the Site analyst, then passed on the second try; security not covered |
| 44-office.jpg | The Office (phase 8): five rooms, the Site analyst raising a hand for your OK with its question in a bubble, open desks in Contractors, the bug board (fake agent) |
| 45-staff-panel.jpg | The Staff panel over the Office: what the Site analyst is doing now, for how long, its counts so far, open the work order or Stop (fake agent) |
| 46-office-job-board.jpg | The job board on the wall (phase 9): two jobs' requirements in To do, Passed and Not passed (² tried twice), and the Contractors room folding two open roles into "2 more" (fake agent) |
| 47-office-laptop.jpg | The Office at 1024 px: the rooms on two rows and the job board on its own line, drawn at full size |
| 48-office-stuck-off-cant-work.jpg | The Office's other states: the Site analyst stuck (quiet over a minute, red "!"), the Automation engineer off duty, a contractor that can't work ("Fix me") (fake agent) |
| 49-clients-release-and-coverage.jpg | Clients after phases 4 and 5: the coverage strip adds Quality and Everywhere, and each card shows its latest build's verdict (demo data) |
| 50-release-no-go.jpg | A client's Release tab: build 42 is No-go, why it stops, the risks, what nobody checked, each requirement on the build, and the builds beside it (demo data) |
| 51-coverage-specialists.jpg | Coverage by question: does it work, is it good to use (accessibility, speed, visual, security), does it work everywhere (browsers, phones, languages), with each specialist's last work order and open tickets (demo data) |
| 52-release-go-with-risks.jpg | An earlier build picked in the Release tab: Go with risks (demo data) |
| 53-new-client-platforms.jpg | New client: Web, with Android, iOS and Desktop app shown as coming later |
| 54-home-client.jpg | Redesign, Home as a client: each site led by whether it can be released, its three areas (works, good to use, everywhere), open bugs, report (demo data) |
| 55-home-project-manager.jpg | Home as a project manager: what waits on you, each test plan's requirements as a bar, release readiness, the team now, coming up (demo data) |
| 56-home-developer.jpg | Home as a developer: bugs to fix across clients, most severe first, the work orders, and the CI commands (demo data) |
| 57-client-overview-light.jpg | A client's new Overview (light): release status, the three areas, what waits on you, the five steps to a release with the next one lit, open bugs (demo data) |
| 58-client-overview-developer.jpg | The same Overview as a developer: bugs first, tabs ordered Bugs, Work orders, Site map (demo data) |
| 59-how-ntests-works.jpg | "How ntests works": shown on first open and from the ? button, with where each kind of user starts and the words |
| 60-projects-new-words.jpg | Projects (was Clients): each website is a project, with its new bugs and latest release verdict (demo data) |
| 61-test-runs.jpg | Test runs (was Work orders): every job the team took on, newest first (demo data) |
| 62-bugs-board.jpg | A project's Bugs board (was Bug tickets): New, Not a bug, Fixed (demo data) |
| 63-restyle-home-dark.jpg | The calmer look: neutral greys, one blue accent, primary buttons in the text colour, no coloured bars (demo data) |
| 64-restyle-overview-dark.jpg | A project's Overview in the calmer look: status dots in place of coloured top bars (demo data) |
| 65-restyle-home-light.jpg | Home in the light theme (demo data) |
| 66-restyle-bugs-light.jpg | The Bugs board in the light theme: severity shows on the badge only (demo data) |
| 67-lab-home.jpg | The "Quality lab" look the person picked: deep navy, violet for the agent, teal for passing work, Sora and IBM Plex Mono, the icon rail (demo data) |
| 68-lab-overview.jpg | A project's Overview in the Quality lab look: the No-go surface, status dots, mono labels (demo data) |
| 69-lab-release.jpg | The Release tab: the gate's verdict large under a RELEASE GATE label (demo data) |
| 70-lab-office-list.jpg | The Live office: the staff strip with status rings (violet working, amber needs you, teal done today), then each person (demo data) |
| 71-lab-run.jpg | A test run: the conversation, and on the right the agent's screen in a browser frame, the brief and progress (demo data) |
| 72-lab-home-light.jpg | Home in the light theme of the same look (demo data) |
| 73-live-office-live-view.jpg | Live office while a test run is going: a small window onto the agent's screen, with who, what they're doing and where; it opens the test run (demo data, the fake agent's screen is a plain colour) |
| 74-live-office-nothing-live.jpg | Live office with nothing running: "No runs live right now" (demo data) |
| 75-vscode-home.jpg | The VS Code look the person asked for: Dark Modern greys, VS Code blue as the one accent, the activity bar with 24 px icons (demo data) |
| 76-vscode-overview.jpg | A project's Overview in the VS Code look (demo data) |
| 77-vscode-office-list.jpg | The Live office in the VS Code look (demo data) |
| 78-vscode-run.jpg | A test run in the VS Code look (demo data) |
| 79-vscode-home-light.jpg | Home in Light Modern (demo data) |
| 80-vscode-bugs-light.jpg | The Bugs board in Light Modern (demo data) |
| 81-titlebar-inbox.jpg | One VS Code-style title bar in place of the Windows bar and the app header: role menu, centred search, window buttons (demo data) |
| 82-titlebar-home-light.jpg | The same title bar in Light Modern (demo data) |
| 83-mascots.png | The ntests mascot (a test tube in goggles and a lab coat) and one per agent, each in its own colour with the tool of its trade; drawn by `apps/desktop/src/components/Mascot.tsx`, shown by `pnpm dev` at /gallery.html |
| 84-mascot-office.jpg | The Live office with each agent's mascot (demo data) |
| 85-mascot-team.jpg | The Team with each agent's mascot (demo data) |
| 86-flat-office.jpg … 91-flat-office-light.jpg | Flat like VS Code (no glows or shadows), VS Code's fonts (Segoe UI, Cascadia Code or Consolas), pages using the full width at 1920 px: Live office, Overview, Team, Settings, Bugs, Live office in light (demo data) |
| 92-judged.jpg … 97-requirements.jpg | New features: Judge a build on the Release tab, Builds and trends, the site map as coloured tiles, a bug's window with Retest and Copy as issue, Logins and data, and Word or PDF requirements (demo data) |
| 98-look-changes.jpg … 100-send-to-github.jpg | Approve or reject changed screenshots, roles with their own logins and a GitHub or Jira tracker, and sending a bug after a confirm (demo data) |
