# Lessons carried from one site to the next

Status: step 1 (the store, harvest, rebuild, message tones) is built: `learning_agent/lessons.py`, `qa lessons`.

## Why

Each site's memory (`knowledge/memory_graph.py`, `learning_agent/understanding/`) is kept apart from every other
site's. A new site starts from nothing, so the agents learn again what they already learned elsewhere:

- what "That code is not right" means (one LLM call per message, per site);
- what a phone or postcode field accepts (a refusal or two per field, per site);
- that a one-time code page needs the form that sends the code run first;
- that a date field takes the date typed part by part, not through its picker.

Mem0 calls this the agent's own memory, as opposed to memory about the user. We take that idea and leave the rest
(embeddings, vector stores, an LLM summarizing events into sentences): see "What this is not" below.

## What a lesson is

A lesson is a fact about how websites behave in general, stated so it can be checked on the next site. Each one comes
from evidence already in the site memories, counted across sites, never summarized by an LLM.

| Kind | Key | Value | Comes from | Used by |
|---|---|---|---|---|
| Tone | a message, lower case, digits as `#` | success or error | `tone:` answers (`judge.py`) | `_tone_of`, before asking the LLM |
| Field shape | a field kind: input type, plus words like phone, postcode, quantity | the shape of a value the site took, and the rules it refused with | `FIELD_VALUE`, `field_rules` | `_value_for`, after the site's own memory |
| Procedure | a page feature and a need, such as `code_field` + "the form that went here" | a fixed sentence for the planner | state needs and `requires` (`site_state.py`) | `context_builder`, as a library prompt |
| Recipe | a control kind: date input, combobox, contenteditable, hover menu | the way of using it that worked: type part by part, pick from the list, hover then click | executor fallbacks that succeeded | `_do_step`, tried first |

A field shape keeps the form of the value, not the value: `+## ## #### ####`, `#####-####`, `YYYY-MM-DD`. Values the
agent typed for emails, passwords and names are never kept as lessons.

## Where lessons are kept

One SQLite file per person, next to the site folders: `<QA_HOME>/lessons.db`.

```sql
CREATE TABLE lessons (
    kind TEXT, key TEXT, value TEXT,
    held INTEGER DEFAULT 0,      -- sites where it held
    failed INTEGER DEFAULT 0,    -- sites where it was wrong
    sites TEXT DEFAULT '[]',     -- hashed hosts, so a site counts once and no client name is kept
    first_seen TEXT, last_seen TEXT,
    PRIMARY KEY (kind, key, value)
);
```

The site memories stay the record. `lessons.db` is derived from them, so it can be deleted and rebuilt
(`qa lessons rebuild`), and holds no client data: hosts are hashed, values are shapes, and messages are only lookup
keys.

## How lessons are made

At the end of a learning run, `harvest(memory, lessons)` reads the site memory and updates the counts. It is plain
code with no LLM:

- a tone the site gave a message is one more site where that tone held, or failed if another site gave the other tone;
- a value a field took, turned into its shape, holds for that field kind; a rule the field refused with is kept with it;
- a learned need, such as "this flow worked only after that flow went to its page", is turned into its page feature
  and the kind of need, then counted;
- a way of using a control that worked, after the first way failed, counts for that control kind.

A site counts once per lesson, however many times it showed it.

## When a lesson is trusted

| State | Rule | Effect |
|---|---|---|
| Candidate | held on 1 site | kept, not used |
| Active | held on 2 or more sites, and wrong on no more than a third of them | used |
| Retired | wrong more often than it held | not used, kept so it is not learned again from one site |

What the site itself shows always beats a lesson. A lesson is only a first guess: the site's own answer is recorded
as usual, and at harvest it counts for or against the lesson.

## How lessons are used

- **Tones.** `_tone_of` looks in the site memory, then at active tone lessons, then asks the LLM. Most messages are
  common ("Please fill out this field.", "Invalid email address"), so this saves most tone calls on a new site.
- **Field values.** `_value_for` keeps its order (site profile, then the site's own memory) and then tries a value
  built to the lesson's shape and rules, before `value_that_fits`. A form gets through the first time more often.
- **Planning.** Active procedure lessons become `LibraryPrompt` objects, with the page features as `applies_when`,
  and join the hand-written prompt library in `guidance_for`. Hand-written prompts win on priority, and the size cap
  (1,200 characters) stays.
- **Controls.** For a control kind with an active recipe, `_do_step` tries the recipe first and keeps its fallbacks.

One page feature is new: `code_field`, a field for a one-time code (`is_code_field`).

## Safety

- **No site text reaches the LLM as guidance.** Procedure lessons are sentences from a fixed list, filled with
  feature names. A message from a site is used only as a lookup key for its tone, never shown to the LLM as a lesson.
  So a site cannot write instructions into lessons that reach the next site.
- **No client data.** Hosts are hashed; values are shapes; messages are keys. The file can be shared between
  testers if wanted, but is never shared by default.
- **Off when asked.** `NTESTS_LESSONS=off` turns lessons off. Benches use an empty lessons file unless given
  `--lessons <file>`, so bench results stay comparable with earlier runs.

## How we know it helps

Learn lessons on some bench sites, then visit a different one for the first time, with and without them:

- LLM calls during learning;
- actions until the first flow that works;
- planted bugs found and false alarms, which must not get worse.

Success: fewer LLM calls and actions, the same bugs found, and no new false alarms. The functional bench's
first-visit run (admin) and the interaction bench are the measures; a new `--lessons` flag on both runs them with a
lessons file built from the other sites.

## Order of work

1. The store, `harvest` and `rebuild`, and tones: the smallest piece, measured in LLM calls saved.
2. Field shapes.
3. Procedure lessons in the planner, with the `code_field` feature.
4. Control recipes.

Each step ships with its tests and a bench comparison, and the next one starts only if the last one helped.

## Step 1, measured

LLM calls in 196 saved bench memories (7,598 calls, about 21 hours of model time):

| Question | Calls | Model time |
|---|---|---|
| Understanding a page and planning flows | 50% | 70% |
| Site overview | 19% | 15% |
| Flows after a message | 20% | 13% |
| Message tones | 9% | 2% |
| Other | 3% | under 1% |

A tone question takes about 2 seconds, so tone lessons can save at most about 2% of model time. Tried offline on
the admin bench site, with lessons from the chain and widget sites: the admin memory holds 2 tone answers, and
lessons answered neither. Step 1 works and is the base the other steps need, but it saves little on its own. A
bench run would take an hour to show that, so it was not run.

What would save time is the planner: it is 70% of model time. Procedure lessons (step 3) aim at the planner's
mistakes, not its cost. Lessons that cut its cost would have to let a page be understood without asking, which
this design does not cover.

## What this is not

- **Not a vector store.** Lessons are looked up by exact keys. Mem0 needs embeddings and nearest-neighbour search
  because it remembers free-text sentences; ours are keyed facts. If a site's memory grows too large for the planner,
  SQLite's own full-text search (FTS5, in Python's standard library) can find the relevant flows and pages without an
  embedding model.
- **Not LLM summaries.** Mem0 has an LLM rewrite events into short memories. A test tool needs the evidence kept
  exactly: the site memories keep it, and lessons are only counts over it.
- **Not memory about the user.** What the person running the tests prefers stays in the app's settings and the site
  profile.
