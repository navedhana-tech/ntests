# Learning agent

Learns any website with the LLM first, and needs the LLM less as it gains experience.

```bash
python run_learning_agent.py https://www.example.com/ --runs 3 --actions 40
```

## How the files connect

```
run_learning_agent.py        Command line: sets up the LLM, browser and safety rules, repeats runs
  learning_agent.py          The loop: read page, decide, run a flow, save what happened
    next_step_decider.py     Decides from memory: ask the LLM, run a flow, open a page, or finish
    llm_advisor.py           Every question sent to the LLM, each one counted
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

## How LLM answers are checked

`local_llm` in `agents/inference.py` is the connection: browser-use's client, a schema-enforced answer, thinking off. `llm_advisor.py` then checks each step, without spending another call:

| Problem in an answer | What happens |
| :--- | :--- |
| Control number doesn't exist | Step dropped |
| Dropdown value that isn't one of its options | A real option is used |
| Value a field can't hold, like a name in a date field | A valid default is used |
| Password field with no test login | Step dropped, and the rest of the flow still runs |
| Action outside `LLM_ACTIONS` | Treated as a normal use of the control, or dropped |

The LLM is told each field's type, hints, whether it's required, and dropdown options, plus what's already been tried on the page. Each run's table reports tokens and how many steps were used, corrected and dropped.

Tried and removed: asking the LLM to copy each control's name as a check on its number. The small model wrote the number there instead, while its numbers were correct, so the check threw away good steps.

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
