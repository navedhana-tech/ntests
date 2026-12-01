# Audit and target architecture

Written 2026-11-10 against commit `5ff7c2a`, from the code and from the last complete OrangeHRM run (`qa_workspace/hrm-fresh8`, 2 visits x 150 actions, Qwen3.5-4B local). Brief: `# PROJECT Autonomous Multi-Agent QA.txt`.

**Status: for review. Nothing in the code has been changed.**

## 1. Verdict

**Refactor, don't rebuild.** The plumbing is sound and tested. Three things at the centre are wrong, and they are why neither agent works like a senior QA yet:

1. **The agent models clicks, not the application.** Knowledge is "flows" (click sequences, most phrased by the LLM) over a graph of controls. There is no first-class *operation* ("create employee": its form, fields, constraints, success signal, where the result shows). So tests can only replay what was seen.
2. **The oracle is "same as last time".** A bug that is there on the first visit is learned as correct behaviour. And when the agent itself fails to do something, that is stored as a fact about the site.
3. **It is too slow to cover a site.** About 20 s per action. One visit of 150 actions takes 50 minutes and tries 4.5% of the controls.

Everything else in the brief (more agents, ML, vector search) is secondary until these three are fixed.

## 2. What the last OrangeHRM run actually produced

| Measure | Value | Reading |
|---|---|---|
| Controls seen / tried | 1523 / 69 | 4.5% |
| Flows known / run | 265 / 49 | 18%; 181 of the 265 are one click ("See what X does") |
| Workflows (journeys) | 0 | no end-to-end path learned |
| Data dependencies | 1 | wrong: "Log in uses data made by Create a Buzz post" |
| State needs | 1 | wrong and contradicted: "Search leave needs POST buzz/posts" |
| Validation rules | 5 | 2 wrong (Buzz post "must match a date-time pattern"); 2 on unnamed inputs |
| Business rules | 38 | 27 seen once; several false: "accepts an empty password", "does not filter the employee list by name", "accepts an emergency contact with no fields" |
| Interaction claims | 187 | 91 contradicted: the graph records every divider, icon and spinner that appears as "Save reveals ..." |
| LLM-planned normal flows that ran | 24 | 11 "did not work": mostly the agent failing (autocomplete, search), stored as site behaviour |
| APIs catalogued | 70 (63 GET) | good, and barely used |
| Test cases | 89 | 36 "page loads", 20 component, 12 "works as before", 12 validation; no boundary, duplicate, role or workflow case |
| Test results | 78 pass, 0 fail, 5 blocked, 6 inconclusive | 0 fail is built in: the cases assert what the agent already saw |
| Test time | 47 min for 89 cases | 32 s per case, a fresh browser each |

The honest parts hold: no false bug, blocked and inconclusive are used correctly, passwords are masked.

## 3. Existing code: keep, change, remove

| Component | State | Decision |
|---|---|---|
| `learning_agent/browser_actions.py`, `exploration/safety.py`, `precommit.py` (safety gate, typed actions, network capture, sign-out) | works, tested | **Keep** |
| `knowledge/memory_graph.py` (SQLite + NetworkX, support/contradict counts) | works | **Keep**; stop writing noise edges |
| `learning_agent/knowledge.py` (claims with status and evidence, package export) | right design | **Keep**; add operations |
| `understanding/api_catalog.py`, `widgets.py`, `page_templates.py`, `field_rules.py`, `test_data.py` | work | **Keep**, become inputs to the operation model |
| `learning_agent/learning_agent.py` (1146 lines, about 35 mutable fields, explores + executes + judges + learns) | works but everything depends on it | **Refactor**: split the flow executor out; the tester should not drive the explorer |
| `flow_verdict.py` + LLM "tone" of messages | shallow | **Replace** with the oracle order in section 5 |
| `advisor.explain_observation` (one LLM call per result, writes "rules") | produces false rules, costs time | **Remove** |
| `understanding/dependencies.py`, `journeys.py`, `site_state.py` | right on the local chain site, wrong on a real one | **Refactor** onto operations and entities |
| `agents/functional/cases.py` | replays knowledge | **Rebuild** as a designer by technique (section 5) |
| `agents/functional/runner.py`, `triage.py`, `bugs.py`, `report.py` (5 states, evidence, clean-browser confirm, one bug per cause) | works | **Keep** |
| `qa_cli.py` (project, learn, knowledge, test, run, report, bugs, bench, doctor) | works, matches the brief | **Keep** |
| Benches (`run_accuracy_check.py`, `run_functional_bench.py`, `run_site_bench.py`) | work; local sites are small | **Keep**, add one admin-style site with planted bugs |
| `archived/` (36,000 lines), `scratch/` | dead | **Remove** from the tree when you agree (git-ignored already) |

Browser capability gaps in our layer: drag and drop, several tabs or windows, downloads, hover-only menus. Iframes and shadow DOM come through browser-use's own DOM tree but have no test here. Each gets added through browser-use's existing actions when a site needs it, not before.

## 4. Target architecture

Not a society of chatting agents. A pipeline of specialists over one shared store (a blackboard: the site's SQLite knowledge), each stage with one job and one output. LLM only where reading is needed; every verdict is code.

```
 URL + test login
       |
       v
 [1 Explorer] --observations--> [2 Modeler] --operations, entities, rules--> KNOWLEDGE (SQLite)
   browser, safety gate           no LLM                                      claims + evidence + status
   LLM: name pages, suggest data                                                   |
                                                                                   v
 [6 Reporter] <-- bugs -- [5 Confirmer] <-- failures -- [4 Executor + Judge] <-- [3 Test designer]
   HTML, bugs, CLI          clean browser re-run          real browser, code oracles   techniques, no LLM
                                                                |
                                                     plug-in checkers on every page:
                                                     visual, accessibility, API (later)
```

| Stage | Job | Uses LLM for |
|---|---|---|
| 1 Explorer | Reach every area, read pages, run each operation once properly, then probe it | naming a page's purpose, proposing realistic values |
| 2 Modeler | Turn observations into operations, entities, field constraints, links between them | nothing |
| 3 Test designer | Cases by technique from the model | nothing (optionally wording titles) |
| 4 Executor + Judge | Run cases, check oracles | nothing |
| 5 Confirmer | Re-run a failure in a clean browser: confirmed, intermittent, environment | nothing |
| 6 Reporter | Report, bug list, traceability | nothing |

**The operation model** (new, the centre of the design):

```
Operation: id, module, page, kind (create | search | update | delete | sign-in | view), entity
  fields[]:   control, label, type, required, min/max length, pattern, options  + where each fact came from
  submit:     control, request (method + route from the API catalog)
  success:    status code, message, where it lands
  shows_in:   the list or page, and the GET endpoint, where the result can be read back
  needs:      operations that must run first (an employee before a leave request)
```

Built by code from what already exists: a form's fields (`task_groups`), HTML's own constraints, the site's refusals (`field_rules`), the write call it sends and the list that reads it (`api_catalog`), the table next to it (`widgets`). "Create employee" and "employee list" join through the entity in the API route. This is what a tester retrieves by feature name, which answers the brief's "retrieve only the employee module" without a vector database.

## 5. How the two priority agents change

**Learning agent**

- *Agent failure is not site behaviour.* After typing or choosing, read the value back. If it did not land, the result is `automation_failed`: retried another way, never stored as knowledge.
- *Knowledge only from evidence.* A business rule exists only as the result of an experiment (sent X, the site answered Y, twice). LLM-written rules go; the LLM's reading of a page stays, marked inferred.
- *Explore operations, not controls.* One pass over every area, then for each operation: once properly, read it back, then its probes. Links already known by their address are not clicked "to see what they do".
- *One LLM question per page template*, not per page (10 employee sub-pages share one).
- *Speed*: measure where the 20 s goes (LLM, settle waits, reloads), then cut. Target 7 s per action or less.

**Functional testing agent**

Cases are designed from each operation by named technique. Each has an expected result with its source.

| Technique | Case | Expected result comes from |
|---|---|---|
| Positive | valid values in every field | server accepts (2xx) **and** the record reads back in `shows_in` |
| Required | each required field empty, one at a time | the site's own `required` or `*` marker |
| Format, equivalence | one wrong-class value per typed field | HTML type, pattern, a refusal seen before |
| Boundary | max length, max+1; min, min-1 | `maxlength`, `min`, `max`, or a limit the site stated |
| Duplicate | the same create twice | reported as an observation unless the site declares uniqueness |
| Dependency | operation without what it `needs` | learned link, observed twice |
| Workflow | create, find, edit, verify | read-back at each step |
| Access | page or operation with no session; with a second role when given | redirect or 401/403 |
| Regression | what was observed twice | previous run (today's cases) |
| Universal | every page and action | no 5xx, no script error, no broken load (exists) |

Oracle order, all code: server answer and read-back, then the site's declared constraints, then universal invariants, then behaviour observed at least twice. A case whose expectation has none of these is `inconclusive`, never a bug. Case fields are extended to the brief's list (priority, preconditions, test data, postconditions).

Defect validation stays as built (clean-browser re-run; confirmed, intermittent, could not re-run) and gains two classes: environment and automation failure.

## 6. What I advise against, and why

| Idea in the brief | Advice | Reason |
|---|---|---|
| Reinforcement learning, GNNs for exploration | No | A site gives a few hundred actions and no reward signal to train on. The gain score in `next_step_decider.py` already does the job of a bandit. Log features per action now; try a small ranker (LightGBM) once several sites of data exist. |
| Vector search, embeddings | Not now | A site's knowledge is hundreds of rows. SQL by module and entity is exact and free. |
| Graph database | No | SQLite + NetworkX holds it; the problem is what is written, not where. |
| Separate security, performance agents | Later | Outside the safety boundary of the first release, and no value until functional verdicts are trusted. |
| UI, accessibility, API agents | As checkers, not agents | They need the same navigation the executor already does: a function run on each visited page. |
| Automation agent | An exporter | Turns passed cases into Playwright scripts with the saved locators. No decisions to make, so no agent. |
| A bigger LLM to fix understanding | Not the fix | The false rules come from asking an LLM to invent rules. Removing the question is cheaper than a better answer. A hosted model stays an option through `LOCAL_LLM_BASE_URL`. |

## 7. Roadmap

Each milestone ends with unit tests, the local benches, and 2 fresh OrangeHRM runs compared with the numbers in section 2.

| # | Milestone | Proof it worked |
|---|---|---|
| 0 | Baseline and profile: time per action split into browser, waits, LLM | a table of where 20 s goes |
| 1 | Honest observations: `automation_failed`, read-back of typed values, remove `explain_observation`, no noise edges | false rules in the package: several to 0; contradicted interaction claims: 91 to under 10 |
| 2 | Speed and exploration by operation | 7 s per action or less; flows run per visit at least doubled |
| 3 | Operation model in the store and the package, `qa knowledge NAME operations` | on the keyed local sites: operations, fields and required flags match the key |
| 4 | Test designer by technique, extended case schema | cases per operation by technique; "page loads" no longer 40% of the suite |
| 5 | Judge with the oracle order; new local admin site with planted first-visit bugs (required not enforced, record not saved, wrong boundary) | planted bugs found with 0 false alarms, including ones present from the first visit |
| 6 | Workflows across operations; a second role and the access matrix | at least one create, find, edit, verify workflow on OrangeHRM |
| 7 | Checkers (visual, accessibility), Playwright export, `qa bench` summary | per checker, against planted faults |

Milestones 0 to 2 touch the learning agent only. 3 is the hinge. 4 to 6 are the functional agent.

## 8. Known limits that stay

- ParaBank sign-up needs an SSN, which the safety gate blocks, so nothing behind its login is testable.
- A 4B local model misreads pages sometimes; its readings are labelled inferred and never decide a verdict.
- Without a requirements document, a wrong behaviour that is consistent, undeclared and returns success (a wrong total, a wrong default) cannot be called a bug by any tool. It is reported as an observation for a person. Acceptance criteria as input (planned in the functional design, not built) is the way to close this.
