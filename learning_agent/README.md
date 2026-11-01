# Learning agent

Learns any website with the LLM first, and needs the LLM less as it gains experience.

```bash
python run_learning_agent.py https://www.example.com/ --runs 3 --actions 40
```

## How the files connect

```
run_learning_agent.py        Command line: sets up the LLM, browser and safety rules, repeats runs
  learning_agent.py          The loop: read page, decide, run a flow, save what happened
    task_groups.py           Which fields each submit-type button acts on
    flow_verdict.py          Judges from evidence whether a flow did what was expected
    page_features.py         What kinds of things a page has, read from HTML
    prompt_library.py        Chooses guidance from prompt_library/ for this page
    made_up_password.py      A made-up password per site, for prototypes
    next_step_decider.py     Decides from memory: ask the LLM, run a flow, open a page, or finish
    llm_advisor.py           Asks the LLM, counts each call, and checks each answer
      context_builder.py     Builds what the LLM is told for each kind of question
    browser_actions.py       Reads the page and acts on it, always through the safety gate
    control_locators.py      Finds a saved control again after the page changes
    learning_memory.py       Stores page meanings, flows, locators and LLM usage
```

## Reused from the rest of the project

| Import | What it gives |
| :--- | :--- |
| `knowledge/memory_graph.py`: `SiteMemory` | The relationship graph. `LearningMemory` extends it |
| `exploration/safety.py`: `ExplorationSafetyGate` | Refuses dangerous actions |
| `exploration/state_engine.py`: `StateEngine` | Lists the controls on a page |
| `exploration/live_page.py`: `collect_page_evidence` | Page text and API calls |
| `exploration/views.py`: `SiteProfile` | Test values and test login, per site |

## What it can do

All 24 browser-use actions, read from its tools registry by `BrowserActions.capabilities()`. Every one
goes through `action_refusal` in `browser_actions.py`, which refuses anything it doesn't list.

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
| Shown only on hover | Not seen yet |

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
| Password field with no test login | Step dropped, and the rest of the flow still runs |
| Action outside `LLM_ACTIONS` | Treated as a normal use of the control, or dropped |

Each run's table reports tokens and how many steps were used, corrected and dropped.

Tried and removed: asking the LLM to copy each control's name as a check on its number. The small model wrote the number there instead, while its numbers were correct, so the check threw away good steps.

## Checking whether flows worked

A flow marked `done` only ran. Its verdict says whether it worked. The LLM states in `expect` what should happen, and `flow_verdict.py` compares that with what was seen, with no LLM call:

| What was seen | Verdict |
| :--- | :--- |
| What was expected | `worked` |
| Something else | `unclear` |
| Nothing, when something should happen (after one more look) | `did_not_work` |

Flows found from page structure usually have no expectation, so they stay `unclear`.

Some results stay `unclear` on purpose, because they say nothing about the site: a flow that fills a field and stops, a link to the page already open, a flow expected to go somewhere after its password was skipped, and an on-page change on a page that also changes by itself.

## Watching it work

In a visible browser, one line at the bottom of the page says what's happening, like `Typing into Email` or `Result: worked`. It names fields but never shows what's typed. It sits outside `<body>` and lets clicks through, so it isn't read as the site's text and can't block anything. It's hidden from screenshots sent to the LLM.

## Passwords

| Option | Password used |
| :--- | :--- |
| `--profile` with a test login | The one named in the profile, read from an environment variable |
| `--allow-test-passwords` | A random one per site, in `made_up_password.txt` in that site's workspace |
| Neither | None, and normal flows needing one are marked `needs_login` |

The LLM is never given the value, and any password it suggests is ignored. It's removed from text the agent saves. A made-up password only signs in to an account the agent itself registered, or on a site that doesn't check.

## Preconditions

Every use of a control passes `_precondition_refusal` in `browser_actions.py`, whoever planned it. It reads real values from the page:

| Situation | What happens |
| :--- | :--- |
| Page still loading, or control hidden or disabled | Waits up to 3 seconds, then doesn't use it |
| `normal` submit with required fields empty, or every field empty | The agent fills them, then submits |
| The empty field is a password with no test login | Flow marked `needs_login`, not attempted |
| `negative` submit | Goes ahead, but only after the normal flow ran, and at most 2 per button per run |

Fields are matched to buttons in `task_groups.py`: the button's `<form>`, otherwise the nearest shared container.

The discipline score must be 0 on every site: `submitted_with_empty_fields`, `used_before_page_ready`, `used_before_control_ready`, `negative_before_normal`. `could_not_read` counts fields it couldn't check, as those weren't verified.

## Measuring accuracy

```bash
python run_accuracy_check.py --runs 2 --actions 25 --label my-change
```

Runs the agent on local clinic, bank, blog and news sites (`tests/sector_sites.py`, where the news site holds traps for false verdicts) and scores it against their answer keys. Results are added to `../accuracy_results.jsonl`, to compare changes.

## When the LLM is used

| Situation | LLM call |
| :--- | :--- |
| Page never seen | `understand_page`, once |
| New fields or buttons on a known page | `understand_page`, at most once per page per run |
| Only new links on a known page | None: saved as more content |
| A form flow gets a message not seen before | `flows_after_message`, at most once per page per run |
| All saved locators fail for a control | `find_moved_control` |
| A control now goes somewhere else | `understand_page` again |
| A flow uses the `extract` action | One call inside browser-use, counted as `extract` |
| Anything else | None: runs from memory |

## Fixed on purpose

Nothing here is specific to a site or sector. Three things are fixed: safety rules, what HTML means
(`action_kind`), and how evidence is stored. The order of work comes from the importance the LLM
gives each flow.

Results are in `../learning_agent_workspace/<host>/`: `site_memory.db` and `site_knowledge.md`.
