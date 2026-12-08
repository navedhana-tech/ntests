# Plan: a Project manager who takes the brief, and the Office

Follows [FACTORY-REDESIGN.md](FACTORY-REDESIGN.md) (phases 1 to 5, done). Same rules: honest AI staff, words before
numbers, nothing in the backend before a screen needs it.

## The idea

Today you are the one who decides which staff member works on what: you start each work order, or build a line.
In a real testing company you hand the **requirements** to one person, who plans the testing, splits it among the
team, follows it up and comes back with a report. That person is a new staff member, the **Project manager**.

And today the work shows as text. A company also has a place you can walk through and see who is busy, who has a
question, who is waiting. That is a new way to look at the Floor, the **Office**, beside today's text view, the **List**.

## Names

| Asked for | Name | Why |
| :--- | :--- | :--- |
| The agent that takes requirements and assigns work | **Project manager** (desk: Management) | The title a client talks to in a testing company. |
| What it writes from the requirements | **Test plan** | The QA word for what is tested, by whom, in what order, and what "done" means. |
| One requirement in it | **Requirement**, each with a status | Covered, Passed, Failed, Not covered (open role), Blocked. |
| Sending the plan off | **Sign off** | You approve the plan before anyone starts. |
| The animated view | **Office** | Desks, staff at work, the bug board on the wall. |
| The text view (today's) | **List** | Rows of staff, needs, and threads, as now. |
| What opens when you click a staff member | **Staff panel** | Their now, progress, conversation, screen, log and tickets. |

The Floor gets a switch, **Office | List**, remembered per person. Both show the same live data (`useLive`), so
neither can say something the other doesn't.

## 1. The Project manager

### What it does, start to end

```
You ──requirements──▶ Project manager ──questions?──▶ You
                           │
                           ▼
                      Test plan  ──you edit, then Sign off──▶  Job
                                                                │
           ┌──────────────┬───────────────┬─────────────────────┤
           ▼              ▼               ▼                     ▼
      Site analyst   Functional tester  Automation engineer   Contractors (by role)
           │              │               │                     │
           └──── results, tickets, screenshots ─────────────────┘
                           │
                           ▼
         Project manager: follow-ups (re-test, next station), then the client report, requirement by requirement
```

1. **Intake.** On a client's new **Requirements** tab you paste or write what the client wants tested (a user story
   list, acceptance criteria, release notes, a Markdown file). The Project manager reads it and may ask up to three
   questions in the thread ("Do you want checkout tested with a real payment form? I'll need forms allowed.").
2. **Test plan.** It turns the text into requirements, each with: the words of the requirement, its kind
   (functional, journey, accessibility, speed, visual, security, automation), the staff member who takes it, the
   order (after what), what passing means, and what it needs from you (forms allowed, a login).
3. **Sign off.** You see the plan as a checklist you can edit: reassign, remove, reorder, change what passing means.
   Nothing runs before you sign off. A requirement whose kind nobody covers stays in the plan as **Not covered:
   open role** (honest, and it shows on Team as the reason to hire).
4. **Assigning.** Signing off starts a **Job**: each staff member gets a work order with their part of the plan.
   Their focus reaches them the way phase 5 built: the requirements as `brief.md` and their own assignment as
   `assignment.md` in the run's inbox, plus a `hint` at start ("Focus on: checkout with a saved address").
   Work runs in parallel where it can (different agents), in order where it must (the Functional tester after the
   Site analyst has mapped the pages it needs).
5. **Following up.** When a work order ends, the Project manager reads what came back (flows, tickets, quality
   checks) against each requirement it covers, and marks it Passed, Failed or Blocked, with the evidence. It may
   start a follow-up inside the signed-off plan (re-test a failed flow once, run the next station). Anything outside
   the plan, or anything risky, it **asks** first, in the Inbox like any staff question.
6. **Report.** At the end it writes the client report by requirement: what passed, what failed (linked tickets),
   what was blocked and why, what nobody covers. The current report export stays, with this as its first section.

### How it is built (honest about a small local model)

The local model is small (Qwen 4B today), so the Project manager is **rules first, the model to read and write**:

- **The model** does what needs language: split the requirements text into items, tag each with a kind, suggest
  focus words and what passing means, write the questions and the report's sentences. Its answers are JSON checked
  against a schema; a bad answer is retried once, then the item is left for you to fill in.
- **Rules** do what must be right: which role takes which kind (a fixed table, contractors matched by their
  manifest `role`), the order (discovery before testing before automation), consent (anything needing forms or a
  login is flagged for you), limits (follow-ups per requirement, work orders per job).
- **Where it runs:** in the backend (`backend/ntests/manager.py`), not as an agent process, because it starts work
  orders and reads every result; it still shows on Team and in threads as a staff member, labelled an AI agent.
  Its thread is the job's own conversation (the "Everyone" lane, with the Project manager speaking first).
- **A better model, when there is one:** Settings gets an optional model address just for the Project manager.

### Backend

- `manager.py`: `read_requirements(text)`, `plan(project, requirements)` → `TestPlan`, `sign_off(plan)` → Job,
  `on_ended(run)` → status updates and follow-ups, `report(job)`.
- Store: `requirements` (per client, versioned), `test_plans` (with each requirement's status and evidence), a job
  links to its plan.
- Running a job: today's plans run steps one after another; a test plan needs steps with **after** (a small
  dependency graph) and parallel steps, within today's limits (one work order per agent per client).
- API: `save_requirements`, `plan_tests`, `get_test_plan`, `update_test_plan`, `sign_off`, `job_report`.
- Agents: nothing new in the protocol. Phase 5's inbox and `hint` carry the focus. The learner already steers by
  hint words; the Functional tester gets the same (run the cases matching the focus first).

## 2. The Office

### What you see

A top-down office drawn in SVG, one room per kind of work, filling the Floor:

- **Desks** for every staff member that exists: the Project manager's desk by the door with a meeting table (the
  intake), then Discovery, Testing, Automation, Contractors. Each **open role** is an empty desk with an "Open role"
  card, clickable to Team.
- **Staff** are drawn as simple figures with their role icon on a badge, never a face or a human name.
- **The wall**: a small **bug board** (new tickets drop onto it) and a **job board** showing each running job's
  requirements as cards moving from To do to Passed or Failed.
- **The client** each staff member works on is a folder on their desk with the client's name.

### What moves (each animation is a real event, nothing decorative)

| Live state or event | In the Office |
| :--- | :--- |
| Working | Typing; their monitor shows their latest screenshot (phase 5 `artifact`) |
| Says something | A speech bubble with the sentence from `say.ts`, for a few seconds |
| Waiting for you (`approval_needed`) | Hand raised, an amber bubble; a click answers it in the Staff panel |
| Waiting in line | Seated, a small "next" chip with who they wait for |
| Stuck (quiet over 60 s) | A red "!" over the desk |
| Free / off duty / can't work | Leaning back / desk lamp off / a wrench sign with the reason |
| Project manager assigns work | A paper flies from the manager's desk to the staff member's |
| Ticket filed | A card flies from the desk to the bug board |
| Work order ends | The folder closes; the job board card moves |

### The Staff panel

Clicking a staff member (or Tab to them and press Enter) opens a panel on the right, without leaving the Office:

- **Now**: client, what they're doing (`nowDoing`), for how long; Stop.
- **Progress**: the work order's numbers (visits, pages read, flows tried, worked, didn't, held back, tickets).
- **Conversation**: the thread and the composer from the work order, answered questions included.
- **Screen**: their latest screenshots, newest first.
- **Log**: the raw log, live.
- **Tickets**: what they filed on this job.
- **History**: their past work orders.
- "Open the work order" goes to today's full page.

### Rules it keeps

- **The List is never worse.** Everything in the Office is reachable in the List, and it stays the default for
  anyone with reduced motion set.
- **Reduced motion:** no flying cards or typing; states shown as still icons.
- **Accessible:** every desk is a button with a label like "Functional tester, working on Toolshop: Trying sign in".
  The live region announces only what needs you.
- **Cheap:** SVG and CSS transforms, no game engine, nothing new to install; animations pause when the window
  is hidden; screenshots load once per change.
- **Scales:** up to about 12 desks on one floor; more contractors fold into a "Contractors" room you can open.

## Phases

6. **Requirements and the test plan.** The Requirements tab, `manager.py` reading requirements into a test plan
   (model plus rules), the questions in the thread, the plan editor and Sign off (which, in this phase, starts the
   job as today's line would). The Project manager on Team.
   *Check:* a real requirements list for the demo shop becomes a plan that names the right staff, flags what needs
   forms, and marks the uncovered kinds as open roles; a bad model answer leaves an item for you, never a wrong run.

   *Done*: `backend/ntests/manager.py`, the `test_plans` table, and the commands `plan_tests`, `get_test_plan`,
   `update_test_plan` and `sign_off`. The model reads the text (thinking turned off, as the agents ask it; its JSON
   is checked, and a requirement with a kind it made up gets the rules' kind); when it can't answer, the rules split
   the text by bullet or line and say so. Rules decide who takes each kind, what needs forms or a login, and the
   questions (forms not allowed for this client; a login it hasn't got). Yes to forms turns on "Submit forms" for
   the client; Later to the login leaves those requirements out, marked as waiting. Sign off saves the plan as a line
   (Site analyst, Functional tester, Automation engineer, then contractors; the analyst is added first when testing
   needs a site map that isn't there) and starts it. On screen: the client's **Requirements** tab (hand over, the
   manager's words, the questions, the plan editor, Sign off and start), the Project manager first on Team, and the
   manager's own model address in Settings.
   Checked with the local 4B model on eight acceptance criteria for the demo shop: read in 11 seconds, each with its
   own "passes when", search and cart to the Functional tester, WCAG and load time partly to the Site analyst, brute
   force as not covered (Security reviewer), Playwright tests to the Automation engineer, and the two questions;
   signing off started the three stations. Before thinking was turned off, the model spent its whole token budget
   thinking and the rules took over. Screenshots 38 to 40.
7. **Assigning and following up.** Steps with `after` and in parallel, `brief.md` and `assignment.md` in the inbox,
   the focus hint at start, the Functional tester steering by focus, status per requirement with evidence,
   follow-ups inside the plan, questions outside it, and the report by requirement.
   *Check:* in a real run, each requirement ends Passed, Failed or Blocked with a link to its evidence, and a
   failed one is re-tested once without asking.

   *Done*: a plan step has `after` (the steps it starts after; missing means the one before, so old lines run as
   they did; `[]` starts beside the first). Sign off chains the built-in staff, who share one memory of the site, and
   starts contractors at once beside them. Each work order gets `brief.md` and `assignment.md` in its inbox and, at
   start, the manager's focus as a hint shown under "Project manager". The Functional tester runs the cases its
   assignment names first (`Only the focus: yes` runs only those). When the line ends, the manager judges each
   requirement from its staff member's work orders: flows matched by shared word stems (two for a requirement of four
   words or more), tickets linked, the Site analyst's automatic checks for the partly covered kinds, a contractor's
   findings for what it was hired for, and the reasons when it can't (waiting for a login, the line stopped, nothing
   tried matches). Then, once per requirement and without asking (neither changes the site): a failed one is tested
   again, and one the tester had nothing for is first mapped by the Site analyst with it in focus, then tested. The
   report by requirement opens the client report, and a job that ended while the app was closed is judged when it is
   next looked at. On screen: a status and its evidence on each requirement, linked to the work order or ticket, and
   the manager's words when the work is back. Screenshots 41 to 43.
   Checked for real on the demo shop, with the local 4B model and a real Chrome: sorting by price and search went to
   the Functional tester, who had no case for either ("My assignment names 0 of 25 test cases"); the manager sent the
   Site analyst to map them with that focus (15 flows in one visit), then the tester tried only those, and both passed
   ("Verify that sorting by price from high to low displays the most expensive items first"); brute force stayed not
   covered. The search pass is weak: it rests on sorting and filtering search results, which shows a search answered,
   not that what came back matched. Word matching can't tell; a model judging evidence against "passes when" could. (Since done: see "Judging against passes when" below.)
   The failed-then-tested-again path was checked with the fake agent. Not built: anything beyond those two follow-ups
   is left to you, with the report saying what is blocked and why; the manager doesn't yet ask in the Inbox.
8. **The Office.** The Office | List switch, the office drawing from `useLive`, the animations in the table, and the
   Staff panel.
   *Check:* every state in the table shows for the right event against a fake-agent job; a question is answered from
   the Staff panel; keyboard only and reduced motion both work.

   *Done*: `screens/floor/Office.tsx` and `StaffPanel.tsx`; the state of each staff member comes from `staffNow` in
   `live.ts`, the same rule the List uses, so the two views can't disagree. Five rooms (Management, Discovery,
   Testing, Automation, Contractors), a desk per staff member and an open desk per role nobody fills yet (it links to
   Team). A desk shows the latest picture from the work order on its monitor, the client's folder, and a figure that
   types while working, leans back when free and raises a hand when it needs your OK, with its words in a bubble for a
   few seconds. A ticket card flies from the desk to the bug board when one is filed, and a paper from the Project
   manager to the desk when the manager's focus arrives; each flight is keyed by its event, so it flies once. The
   Staff panel opens over the right of the floor: Now (what it's doing, for how long, the counts so far, open the
   work order, Stop), Conversation (answer its questions here), Screen, Log (refreshed while running), Tickets and
   History. Office or List is remembered; List is the default when the system asks for reduced motion. Desks are
   buttons (Tab, Enter or Space); Escape closes the panel and puts focus back on the desk; who waits for you is
   announced to screen readers; animations pause while the window is hidden. Screenshots 44 and 45.
   Checked against a fake-agent job: working, waiting for you, waiting in line and free each showed for their event,
   both flights fired once, a question was allowed from the Conversation tab and the desk went back to working, and
   the keyboard path worked. Later checked too (screenshot 48): stuck (a fake agent quiet for 75 s: a red "!"), off duty
   (an agent turned off: greyed, lamp off) and can't work (a contractor whose `agent.json` can't be read: a "Fix me"
   sign), with the List showing the same four states. Reduced motion was simulated in the page, as the browser can't
   set the system setting: with `matchMedia` answering reduced and the stylesheet's reduced-motion rules applied, the
   Floor opened on the List, and in the Office no animation ran, the job cards' transition was 0 s, the Staff panel
   opened without sliding and no flight showed. Not checked with the system's own setting turned on.
9. **Polish.** The job board on the wall, the Contractors room, sizes from a laptop screen to a wide monitor,
   screenshots and docs.

   *Done*: the **job board** on the wall shows each client job signed off in the last day, while it runs and after:
   one card per requirement in To do, Passed or Not passed (failed red, blocked amber, not covered grey, ² when tried
   twice; the full requirement on hover). A card keeps its place in the drawing when it changes column, so it slides
   across when the Project manager reports back (it doesn't with reduced motion). It asks again every 10 s while a
   job is open; Enter or a click opens the first job's requirements. A **full room** (four places) shows three desks
   and "N more" in the last place, with the folded staff's badges and whether one works or waits for you; opening it
   lists them beside the Office, each opening its own Staff panel (or Team for an open role), and Escape gives focus
   back to that place. **Sizes**: below 860 px of floor the rooms go on two rows (three and two) and the job board
   takes its own line, so a laptop draws everything at full size or larger; on a wide monitor the Office follows the
   page's width, up to 1280 px. Also fixed: a job signed off or started outside the Floor now shows at once (a work
   order nobody has seen reloads the lines too), not up to a minute later. Screenshots 46 and 47.
   Checked against a fake-agent job on Fake shop with six requirements, beside the real Toolshop job: all six
   started in To do, the manager showed "Following up", and when it reported back R6 went to Passed and R1 to R5 to Not
   passed with their re-tests marked; the Contractors room folded two open roles behind "2 more" and the list opened and
   closed from the keyboard; 1024, 1280 and 1920 px each drew correctly. The slide, sampled: a card moved 200 px
   was at 12, 147 and 200 px of the way after 100, 400 and 900 ms.

### Judging against "passes when" (after phase 9)

Word matching still finds which flows are about a requirement, but no longer decides on its own. Before a requirement
counts as passed, the model reads what the tester did and saw in those flows against the requirement's "passes when"
(temperature 0, so the same evidence gets the same answer). If it doesn't show it, the requirement is blocked with the
model's reason ("What they tried doesn't show it passes: ...") and gets the follow-up a requirement nobody reached gets:
the Site analyst maps it with that focus, then the tester tries again. A failure is read the same way: if what the
tester saw meets "passes when" anyway, it is blocked as "Marked as not working, but what the tester saw looks like it
passes; check it yourself", for a person to decide instead of chasing a false bug. Either way the model's sentence is
added to the evidence; when the model doesn't answer, the word match stands as before. In `manager.py` (`_check`).

How the evidence is read, after real runs showed what went wrong:

- **A case's own result is the tester's final word.** The Functional tester reports each case around the flow it replays
  (the case, then the replay and its result, then the case's result). The manager used to keep the replay's result and
  drop the case's, so "did not work" stood where the tester had said "unclear: review, not a bug". Now the case's
  result decides and the replay's details are kept with it (`_flows`).
- **What a flow used and entered is in its result.** The tester's result now starts with it, such as "used Sort products;
  entered 'Price (High - Low)'" or "used Sort products, Hand Tools, Hammer and 4 more; entered nothing" (passwords never),
  and what happened is cut short so the facts after it (page errors, what the site said, checks) fit
  (`learning_agent.py`, `_entered`). The model is told a flow's name is only what it meant to do: a flow called "Confirm
  that the search functionality filters the catalog" that ticked category boxes is not a search.
- **A search types its own word.** A search box used to get the last value it took ("Test", which finds nothing) instead
  of the flow's planned word ("Drill"); form fields still keep what the site accepted (`_is_search`).
- **Every matching flow is read, closest first, one at a time.** The best word match was often the wrong flow ("Verify
  that sorting..." that never chose an order), and a 4B model reading six flows at once missed the one that showed it.
  Now up to four are read one by one, and one that shows it is enough (`_check`, `_check_one`).
- **Unclear is read too.** If what the tester saw meets "passes when", it passes with "The tester couldn't tell; read
  against passes when: ..."; if not, it is mapped and tried again like a requirement nobody reached.
- **A pass stands.** A later work order sent for another requirement, that only couldn't show this one, no longer undoes
  an earlier pass or fail; a later pass or fail still counts.

Checked for real with the local 4B model and a real Chrome on the demo shop, over five jobs on "sorted by price from high
to low" and "searching shows matching results". The phase 7 search "pass" (sorting and filtering results) is caught.
The real false failure of a search (only tape products came back, marked not working, most likely over an unrelated 401
error) turned out to be the case/replay mix-up and now reads as unclear. Each later run exposed the next problem above.
With all of them fixed, the last job, re-judged: sorting passed, credited to the flow that chose "Price (High - Low)" and
saw the list reorder. Search was first blocked: the flow that typed "Drill" and got only drills back shared a single word
with the requirement ("search"), as did a dozen filter and sort flows, so word matching never brought it to the model.
Three changes followed:

- **A second look at what worked.** When word matching leaves a requirement blocked, the model also reads the flows that
  worked and share any word with it, ranked by the words in what they did as well as their name ("entered 'Drill' ... 4
  products found for 'Drill'" ranks above "entered nothing"), up to four, one at a time. Only a yes counts; a no leaves the
  requirement as it was (`_from_run`). The last job, re-judged this way: search passed, credited to the Drill search, with
  "The tester entered a search term and saw results matching that term."
- **A search box gets a real search.** The Site analyst plans "Search for products matching '<word>'" for a form whose
  one field is a search box, with a word several linked items on the page share ("Pliers" in "Combination Pliers" and
  "Slip Joint Pliers"; a word on most links, like "Compare", is the layout's), unless that box was already typed into
  (`structural_flows`, `search_word`).
- **A "search" that never uses the search box is dropped.** An LLM-planned flow whose goal says search but whose steps
  only tick filters is left out, noted as `llm_flow_misnamed` (`llm_advisor.py`).
- **A real search ranks with the main features.** A flow that types a word into a search box is planned at importance 5,
  whoever planned it. At 4 it lost to sign-up, filter and form flows, and two 25-action visits never ran one. Now a fresh
  visit to the demo shop (forms allowed, as the project has) ran it second: "Hammer" found 6 products, all hammers.

Phases 6 and 7 touch the backend (`manager.py`, `plans.py`, the store, `api.py`) and the Functional tester.
Phase 8 is screens only. Each phase can ship alone: after 6 you already hand over requirements and get a plan.

## Not in this plan

- Reading Word or PDF requirement files (paste their text; a reader can come later).
- The Project manager talking to the real client, or sending anything outside the app.
- Estimating time or cost per requirement.
- A 3D or game-engine office.
