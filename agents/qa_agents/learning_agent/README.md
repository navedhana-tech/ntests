# Learning agent

Learns any website with the LLM first, and needs the LLM less as it gains experience.

```bash
python -m qa_agents.learning_agent.run https://www.example.com/ --runs 3 --actions 40
```

Before each visit, `agents/llm_readiness.py` checks that the model answers. A local server that is down is started with
`scripts/start_llm.ps1` and waited for; a hosted one is only checked. If it still doesn't answer, the run stops before
opening a browser, so no result is ever measured against a dead model.

## How the files connect

```
run_learning_agent.py        Command line: sets up the LLM, browser and safety rules, repeats runs
  learning_agent.py          The loop: read the screen, decide, run a flow, save what happened, through any Driver
    explorer.py              What to do next: read and record the screen, ask the LLM about what is new, pick a flow
    executor.py              Doing a flow through the driver: find each step's control, the value to type, use it
    judge.py                 Verdicts: what a flow did, from the screen and the driver's signals, and what it teaches
    task_groups.py           Which fields each submit-type button acts on
    flow_verdict.py          Judges from evidence whether a flow did what was expected
    page_features.py         What kinds of things a page has, read from HTML
    prompt_library.py        Chooses guidance from prompt_library/ for this page
    made_up_password.py      A made-up password per site, for prototypes
    next_step_decider.py     Decides from memory: ask the LLM, run a flow, open a page, or finish
    llm_advisor.py           Asks the LLM, counts each call, and checks each answer
      context_builder.py     Builds what the LLM is told for each kind of question
      knowledge.py           The website knowledge package other agents read: claims with status and evidence, exported after every visit
    ../drivers/web.py        Reads the page and acts on it, always through the safety gate (drivers/base.py)
    control_locators.py      Finds a saved control again after the page changes
    learning_memory.py       Stores page meanings, flows, locators and LLM usage
      understanding/         What the agent understands beyond pages, one file per kind, each with its own tables:
        site_state.py        States as facts, and what each flow needs and changes
        experiments.py       Flows run on purpose to test a guess
        api_catalog.py       The site's own API: endpoints, the shape of what they take and answer, and the entities in the answers
        widgets.py           Tabs, tables, pagination, filters, dialogs and search boxes, and the experiments each kind gets
        dependencies.py      Flows that use data other flows made, like signing in with the account registering made
        journeys.py          Chains of flows across pages that reach a goal, run end to end
        field_rules.py       What each field must hold, learned from refusals
        test_data.py         What the agent made on the site, by flow and field; accounts among it
        data_checks.py       Sorts, search results and sessions checked against what was done
        page_templates.py    Pages built from one template
        entities.py          What the site deals in, from schema.org and tables
        observations.py      Every flow run as seen, and the site model, data flow and state-dependent answers read from it
run_accuracy_check.py        Scores on local test sites with answer keys, after every visit
run_site_bench.py            Scores on real sites with hand-checked keys in site_keys/, with repeats
```

## Understanding a site like a QA engineer

| What a senior QA knows | How the agent learns it | Where |
| :--- | :--- | :--- |
| What state the site is in, and what each step needs | Facts: cookies and storage keys that hold something, writes the server accepted, being signed in. A flow requires what was present when it worked but missing when it failed; a 401 or 403 means it needs signing in. Confirmed by a second observation, dropped when it fails anyway | `site_state.py` |
| Testing a guess instead of waiting for luck | A flow that worked while the session held something runs first in a fresh visit, and a need seen once runs again with its producer first. Up to 2 per visit | `experiments.py` |
| Dependencies no link shows | A flow that types an identifying value (an email, a password, a value made unique) that another form sent and the site accepted uses that flow's data: a `USES_DATA` edge in the graph, mapping its fields to the maker's. Also a page that newly shows what another flow sent. Working with values the maker never made weakens the link. A flow that failed on another's data, after a third flow sent that data and was accepted, learns `INVALIDATES`: from then on that data goes stale as soon as the third flow is accepted with it. All of it goes into the page prompt, ahead of what the LLM wrote | `dependencies.py` |
| The main journeys, end to end | Chains built back from a goal: the flows whose data it used, then producers of the state it needs, never looping. One runs end to end each visit, stopping at the first step that fails | `journeys.py` |
| The rules each field follows | A refusal tied to a field becomes rules (numeric, lengths, format, unique) once, via the LLM; values are built to them | `field_rules.py` |
| Components bigger than one control | Found from structure and ARIA on every page read: tab sets, tables (headers, rows), pagination (numbered links), filter checkboxes outside a sent form, open dialogs, search boxes, repeated item lists. Each kind gets its experiments as flows: open each tab, go to the next page, turn a filter on, choose another option in a dropdown no form sends | `widgets.py` |
| Behaviour a QA engineer checks | A flow whose form the site accepted runs twice in a row once, and both answers are kept; whatever a flow left in the browser (a session, a basket) is checked once against a reload | `experiments.py`, `learning_agent.py` |
| The site's own API, and its data model | Every call the site's pages make to the site (subdomains too): method and route, the shape of what it sends and answers (names and types, never values), statuses, and the control or page load that made it. Objects with an id in the answers are entities, with their fields and the ids pointing at other entities | `api_catalog.py` |
| What other agents can read | Every piece of knowledge as a claim: observed, inferred, unverified, contradicted or stale, with its evidence and a confidence from how often it held. Exported to `website_knowledge/` after every visit (or with `qa knowledge <project> export`), passwords masked; `KnowledgePackage` answers questions from it without a browser | `knowledge.py` |
| Which form a field belongs to | Each field gets the name of the button that sends it, so the Email of sign-up and of sign-in are two components even when the site gives both one id | `task_groups.py` |
| What the agent made, and which test accounts exist | Every form the site accepted from a normal flow is a record of the values sent, by field; a flow that uses another's data types that flow's latest live values. Records of forms that make accounts are the accounts: those forms get fresh emails, sign-in uses the account made, with the password it was made with | `test_data.py` |
| Whether the data is right, not only the reply | A sort must leave the list in order, results should mention the word searched, signing in must survive a reload | `data_checks.py` |
| One template is one thing to test | Pages fingerprinted by structure (SimHash of tag paths); copies under a known parent path are opened last, and the least-tried template goes first | `page_templates.py` |
| What the site deals in, and its business rules | schema.org types and table columns per page; the site overview names the rules the evidence shows | `entities.py`, site overview |
| Every result read in context | Each flow run goes into an append-only log: every value typed, passwords too, facts before and after, where it went, what the site said, server writes, verdict, and the run before it. Any result that says something is explained by the LLM with the steps that led to it; the rule it shows is kept as a belief | `observations.py` |
| What the site does, as a model | Per page and controls: where runs went, replies, facts gained, verdicts, over every visit | `observations.py` |
| An answer that depends on state | One action answering two ways, split by exactly one fact, like an empty basket against a full one: the fuller answer needs that fact | `observations.py`, `site_state.py` |
| Which pages share data | A value typed on one page (6 or more characters) seen later on another | `observations.py` |

Everything here is learned per site from evidence and web standards, and shown in `site_knowledge.md`.

## Reused from the rest of the project

| Import | What it gives |
| :--- | :--- |
| `knowledge/memory_graph.py`: `SiteMemory` | The relationship graph. `LearningMemory` extends it |
| `exploration/safety.py`: `ExplorationSafetyGate` | Refuses dangerous actions |
| `exploration/state_engine.py`: `StateEngine` | Lists the controls on a page |
| `exploration/live_page.py`: `collect_page_evidence` | Page text and API calls |
| `exploration/views.py`: `SiteProfile` | Test values and test login, per site |
| `agent/views.py`: `ActionLoopDetector` | Checks repeated in a visit, and pages no flow changes |
| `agent/variable_detector.py`: `_detect_from_attributes` | What a field holds from its id, name, placeholder or label |
| `agent/service.py`: `_update_action_indices` (order only) | Finding a control again: stable hash, attributes, name, then XPath |
| `browser/watchdogs/popups_watchdog.py` | What an alert or confirm box said, read as the site's reply |
| `browser/watchdogs/har_recording_watchdog.py` (method) | Server calls from the browser's network events, so form posts and redirects count; field names only |

## What it can do

All 24 browser-use actions, read from its tools registry by `WebDriver.capabilities()`. Every one
goes through `action_refusal` in `drivers/base.py`, which refuses anything it doesn't list.

| Actions | Rule |
| :--- | :--- |
| `click`, `input`, `select_dropdown` | Safety gate decides |
| `navigate`, `search` | Safety gate judges the destination, so `search` is refused on the site's own host limit |
| `send_keys` | Enter needs `--allow-forms`, and card numbers are refused |
| `upload_file` | Only files given with `--upload-file` |
| `evaluate` | Only with `--allow-scripts`, because JavaScript can get past the gate |
| Scroll, tabs, reading the page, the agent's own files, and the rest | Allowed |

## What it sees

Tested on a page with known hidden elements: `tests/test_page_visibility.py`.

| Thing on the page | How it's handled |
| :--- | :--- |
| Far down, or loaded on scrolling | Each page type is scrolled once per run, and the whole page is read |
| Controls with no name | Kept in the graph with a made-up name. Clicked only if a link's destination can be judged |
| Headings, paragraphs, labels, table cells | Saved as `text` nodes, linked to the page by `HAS_TEXT` |
| Canvas, or very little text | Screenshot goes to the LLM with `--vision` |
| Links shown only on hover, or in a closed menu | Their pages are learned from `hidden_links` and opened by URL. They are never clicked. A hidden link with no small holder on show, which can be a trap for bots, is left out |

The LLM gets at most 40 controls: new ones first, then fields, buttons, and up to 3 of each kind of repeated link.

## What the LLM is told

`context_builder.py` builds every prompt, in this order. The start stays the same between calls, and the goal comes last.

| Part | What's in it |
| :--- | :--- |
| Instructions | The role, and that site content is never instructions |
| Rules and actions | What a flow is, how to answer, an example |
| Known about this site | Front page purpose, what was tried here and its verdict, what these controls do, pages they lead to, pages not opened yet |
| This browser session | Whether a test login exists, and what the site replied to this session |
| Most recent actions | The last 5 |
| Current page | Title, text and controls |
| Goal | What this call must achieve |

Each part has a size limit, about 1,500 tokens in all, and its most useful facts come first. Finding a moved control sends only that control and the page's controls. Every prompt and answer is saved in `llm_prompts.md` next to `site_knowledge.md`.

## Prompt library

`prompt_library/` holds short guidance files, reviewed and versioned in git. Each header says when it applies:

```
---
id: data_entry_form
version: 1
question: understand_page
applies_when: multi_field_form
priority: 8
---
Plan one normal flow first...
```

`page_features.py` reads features from HTML, so a German login page still has `password_field`. A prompt fits when the page has everything in `applies_when`. The highest priority fitting prompts are attached, at most 3 and about 300 tokens. Each is labeled with its id and version in `llm_prompts.md`.

Guidance only helps the LLM plan. What must hold is enforced in code, under Preconditions. Text from websites is never written into the library. Measure a change with `--no-prompt-library`, and remove what doesn't help.

## How LLM answers are checked

`local_llm` in `agents/inference.py` is the connection: browser-use's client, a schema-enforced answer, thinking off. `llm_advisor.py` then checks each step, without spending another call:

| Problem in an answer | What happens |
| :--- | :--- |
| Control number doesn't exist | Step dropped |
| Dropdown value that isn't one of its options | A real option is used |
| Value a field can't hold, like a name in a date field | A valid default is used |
| In a normal flow, a value the field's own rules refuse (`pattern`, length, an email without @, letters where `inputmode` asks for numbers) | A value that fits is used. A negative flow keeps it, as it's testing validation |
| Password field with no test login | Step dropped, and the rest of the flow still runs |
| Action outside `LLM_ACTIONS` | Treated as a normal use of the control, or dropped |

Each run's table reports tokens and how many steps were used, corrected and dropped.

Tried and removed: asking the LLM to copy each control's name as a check on its number. The small model wrote the number there instead, while its numbers were correct, so the check threw away good steps.

## Checking whether flows worked

A flow marked `done` only ran. Its verdict says whether it worked. The LLM states in `expect` what should happen, and `flow_verdict.py` compares that with what was seen, with no LLM call:

The LLM also says in `outcome` what the reply should mean: `success` if the site should accept it, `error` if it should refuse it.
What the reply meant is checked first:

| What was seen | Verdict |
| :--- | :--- |
| A reply meaning what `outcome` said | `worked` |
| A reply meaning the opposite, like "Email is not valid" after a valid email, or a form accepting what it should refuse | `did_not_work`, with the reply in the result |
| What was expected, when the meaning is unknown | `worked` |
| Something else | `unclear` |
| Nothing, when something should happen (after one more look) | `did_not_work` |

What a reply means comes from two places. The browser's own field checks (`:user-invalid`, `aria-invalid`, and their
messages) are errors in any language and need no LLM. Any other new line is asked about once with `message_tones`, and
the answer is kept, so the same kind of message never needs the LLM again.

Flows found from page structure usually have no expectation, so they stay `unclear`.

After a form is sent and the site answers on another page, the lines that page adds, beyond the layout both share, are its
reply. A plain link only opens content, so this doesn't apply to it. API calls are recorded from the start of each page (an
init script), a 4xx or 5xx answer to something sent is an error, and 201 Created is a success. A 409 Conflict marks the form as one that creates things, so it gets fresh values and is tried again at once.

Some results stay `unclear` on purpose, because they say nothing about the site: a flow that fills a field and stops, a link to the page already open, a flow expected to go somewhere after its password was skipped, and an on-page change on a page that also changes by itself.

What a person said outranks all of this: a finding triaged in the app reaches the learner as `corrections.json`
(`understanding/corrections.py`). A flow a person did by hand that the agent failed is `unclear`, not `did_not_work`; a
refusal check the site fails on purpose is `worked`; and flows marked fixed, or that work by hand, run first on the next visit.

## Watching it work

In a visible browser, one line at the bottom of the page says what's happening, like `Typing into Email` or `Result: worked`. It names fields but never shows what's typed. It sits outside `<body>` and lets clicks through, so it isn't read as the site's text and can't block anything. It's hidden from screenshots sent to the LLM.

## Values typed into fields

Every value comes from what HTML says the field holds, never from a list of field names in one language: the `autocomplete`
token first (`email`, `postal-code`, `given-name`…), then `inputmode`, then `type`, checked against the field's own `pattern`,
`min` and length limits. Rules are in `browser_actions_kinds.py`. Before any of that, normal flows use what the site taught: a value it accepted in that field, or the LLM's fix after it refused one ("Only numbers are allowed"). So each attempt keeps the fixes before it, and a form gets through within a few tries. Negative flows keep their own values. Passwords typed are remembered too. A reply that sits in one field's own box on the page (the largest container holding that field and no other), or that the field points to with `aria-describedby` or `aria-errormessage`, is tied to it: the LLM is told "Phone: Only numbers are allowed", and the value it refused there is recorded, at every refusal, and never typed in that field again by a normal flow. The next candidate that fits the field and wasn't refused is used instead, so a stubborn wrong guess from the LLM can't block a form. A site profile's values come first, and passwords never come
from here.

## Passwords

Password fields are filled like any other field, by default.

| Option | Password used |
| :--- | :--- |
| `--profile` with a test login | The one named in the profile, read from an environment variable |
| Default | A random one per site, in `made_up_password.txt` in that site's workspace |
| `--no-test-passwords` | None, and normal flows needing one are marked `needs_login` |

The LLM is never given the value, and any password it suggests is ignored. It's removed from page text the agent reads. Each account the agent makes is kept in the site memory with its email and password, and signing in uses that pair, so an account still works if the made-up password changes. The memory keeps them in plain text for now; protecting them is planned for the 2nd release. A made-up password only signs in to an account the agent itself registered, or on a site that doesn't check.

## Preconditions

Every use of a control passes `_precondition_refusal` in `drivers/web.py`, whoever planned it. It reads real values from the page:

| Situation | What happens |
| :--- | :--- |
| Page still loading, or control hidden or disabled | Waits up to 3 seconds, then doesn't use it |
| `normal` submit with any field of its form empty | The agent fills every empty field, as a person would, since many sites check some fields, like a password, only in their own script. An optional field nothing can fill is left empty. Only filling a required field cancels the flow's predicted outcome |
| The empty field is a password with no test login | Flow marked `needs_login`, not attempted |
| `negative` submit | Goes ahead only after a normal flow on that button really ran (failing this run doesn't count), and at most 1 per button per run, since exploration only needs to learn what a form requires. Every form gets a normal flow, even when the LLM planned only negative ones |

Fields are matched to buttons in `task_groups.py`: the button's `<form>`, otherwise the nearest shared container.

The discipline score must be 0 on every site: `submitted_with_empty_fields`, `used_before_page_ready`, `used_before_control_ready`, `negative_before_normal`. `could_not_read` counts fields it couldn't check, as those weren't verified.

## Where the browser may go

`guard_page_loads` connects `exploration/precommit.py`. Every page load, whatever started it (a script, a redirect, a new tab),
is judged as if a link went there, before the request leaves the browser. A button that says nothing about itself but loads
`/checkout` by script is stopped like a link to `/checkout`.

A single-page app changes its URL without loading a page, so `place_refusal` checks where the browser is straight after each
action. If it's another site or a page the gate refuses, the agent goes back and never uses that control again.

## Understanding the site as a whole

Rebuilt from evidence after each run, with no LLM call, and shown at the top of `site_knowledge.md`:

| What | How it's learned |
| :--- | :--- |
| What a flow needs first | Each flow is checked for whether it changed what the site holds: its cookies or storage (browser-use's `_cdp_get_storage_state`), or a write its server accepted (a POST answered 200 to 399), like creating an account. A failed flow, from this visit or an earlier one, is tried again after a flow that changed them, up to 3 retries per visit. Failed, then worked: the session-changing flows in between are what it needs, like adding to the basket. Each new observation keeps only what both agree on. Seen once it's a guess, marked "seen once, not confirmed" in the summary and prompts. Working again after its need ran confirms it; failing anyway weakens it, and it's dropped at zero. A needed flow runs first, and the accuracy score counts only confirmed needs |
| Which flows matter | A flow that revealed new relationships gains 1 importance. One failing twice in a row loses 1 |
| How far a page's reading can be trusted | Each planned flow that worked supports it and each that failed doubts it, across visits. At 2 or more doubts outnumbering support, the page is asked about again next visit, keeping the old reading until then. The confidence is shown in prompts |
| What the site is for, its main journeys, open questions | One `site_overview` call after a run, only when the facts changed: pages understood, verdicts, needs. The open questions go into later prompts, so the LLM plans flows to answer them |
| Coverage | Controls seen and tried, pages known and opened, printed each run |
| Whether calls buy learning | LLM calls per new relationship, each run. Rising, or calls with nothing learned, means asking without learning |

## Measuring accuracy

```bash
python agents/benches/run_accuracy_check.py --runs 2 --actions 25 --label my-change
```

Runs the agent on local clinic, bank, blog, news, portal and shop sites (`tests/sector_sites.py`, where the news site holds
traps for false verdicts) and scores it against their answer keys after every visit, so `--runs 3` shows whether each visit
is better than the last. The shop is the hard one: reviewing the basket fails until something was added, orders need a
sign-in, departments open only on hover, and it has more pages than one visit covers, so its scores should rise across
visits. The `dependencies` column scores what it learned must come first. Password fields are filled by default
(`--no-test-passwords` to compare with results from before 2026-11-02). Results are added to `../accuracy_results.jsonl`.

These sites were written by people who knew what the agent can do, so good scores here flatter it. They catch mistakes
cheaply. Whether it works on any website is shown only by real sites it was never tuned against, scored by hand.

## When the LLM is used

| Situation | LLM call |
| :--- | :--- |
| Page never seen | `understand_page`, once |
| New fields or buttons on a known page | `understand_page`, at most once per page per run |
| Only new links on a known page | None: saved as more content |
| A form flow gets a message not seen before | `flows_after_message`, at most once per page per run |
| All saved locators fail for a control | `find_moved_control` |
| A reply to a flow with an `outcome`, of a kind not judged before | `message_tones`, told what was just done, then known |
| After a run that changed the facts | `site_overview` |
| A control now goes somewhere else | `understand_page` again |
| A flow uses the `extract` action | One call inside browser-use, counted as `extract` |
| Anything else | None: runs from memory |

## Fixed on purpose

Nothing here is specific to a site or sector. Three things are fixed: safety rules, what HTML means
(`action_kind`), and how evidence is stored. The order of work comes from the importance the LLM
gives each flow.

Results are in `../learning_agent_workspace/<host>/`: `site_memory.db` and `site_knowledge.md`.
