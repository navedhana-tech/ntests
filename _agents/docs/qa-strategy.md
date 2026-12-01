# QA Strategy: How the Agents Test a Website

Status: proposal for review. Date: 2026-10-31. Baseline: commit `46e74f3`.

**Goal:** given a website, work the way a senior QA does. Understand the site first, plan by priority, test the flows that matter, then try to break them, and document everything that is wrong or doesn't meet requirements.

```
Collect -> Understand -> Plan -> Priority flows -> Negative -> Edge cases -> Other techniques -> Confirm -> Document -> Learn
```

No active testing starts before the site model and the test plan exist. Both are saved, so a person can review what the agents understood before trusting what they found.

---

## 1. Collect: store what analysis needs

Today's snapshots keep controls, forms and errors. Analysis also needs:

| New data | Why |
| :--- | :--- |
| Visible page text | Business meaning, values to compare, error messages |
| API requests and responses | What the server did, compared with what the screen says |
| Structured values (prices, totals, counts, dates) | Consistency checks between pages |
| Element positions and sizes | Layout checks |

Tokens, cookies and passwords are scrubbed before storage, as snapshots already do, and a test checks for leaks.

---

## 2. Understand: build the site model

The output is `site_model.json` and a readable `site_understanding.md`. Each perspective answers a different question.

| Perspective | Source | Question | Example finding |
| :--- | :--- | :--- | :--- |
| Structure | Graph | How are pages connected? | Hubs, dead ends, one-way paths |
| State | Graph + snapshots | What do actions change, and can they be undone? | Add has no observed remove |
| Meaning | Vectors | Which pages are alike, and which stands out? | 9 product pages have a price, 1 doesn't |
| Business | LLM on page text | What is this site for, and who uses it? | Page purposes, user roles, workflows, rules |
| Data flow | Network traffic | Which API backs each action, and which values travel? | List shows 5 items, API returned 6 |
| Inputs | Database (forms) | What can users enter, and under what rules? | Email field with no validation |
| Coverage | Database | What was never tried? | Controls and paths not exercised |
| Risk history | Database across runs | What failed or changed? | Changed page, unstable flow |

**The site's own database.** The agents can't see it from outside, so API traffic is the closest view. For a site you own, read-only database access could later confirm that saved data matches the screen.

---

## 3. Requirements: what "correct" means

A mismatch needs something to compare against. Sources, strongest first:

| Source | Example | How a mismatch is labelled |
| :--- | :--- | :--- |
| **Provided requirements** | `--requirements requirements.md`: PRD, user stories, acceptance criteria | Requirement mismatch, citing the requirement |
| **The site's own statements** | "Free shipping over $50", "Password must be 8 characters" | Contradicts the site's own text |
| **Web standards and conventions** | Broken link, 500 error, form without validation | Defect |
| **Inferred by the LLM** | "This is a cart, so totals should add up" | Needs confirmation, never reported as a confirmed bug |

Requirements are optional. Without them, the report says requirement conformance was not checked, and which expectations were inferred.

Each requirement becomes a row in a **traceability matrix**: requirement, flows that test it, result. A requirement with no test shows as not covered.

---

## 4. Plan: rank before testing

The output is `test_plan.md`, listing what will be tested, in what order, and why.

**Priority = business impact x likelihood of failure.** Cost to test breaks ties.

| Signal | Raises priority |
| :--- | :--- |
| Business | Money, login, data entry, a site's main purpose |
| Graph | Pages many paths depend on |
| Requirements | Named in the requirements |
| History | Failed before, or changed since the last run |
| Coverage | Important and never tested |

| Level | Meaning | Example |
| :--- | :--- | :--- |
| P0 | Site is unusable if this fails | Home page, login, main purchase or contact flow |
| P1 | Main features | Search, filters, cart changes, account pages |
| P2 | Supporting features | Sorting, pagination, profile settings |
| P3 | Rarely used or informational | Terms, about pages |

Each phase below runs P0 first. **If a P0 flow fails, testing that depends on it stops, and the report says why**, instead of producing a pile of follow-on failures.

---

## 5. Execute, in this order

### Phase A: priority flows (does it work?)
Complete user journeys, not single clicks. For example: browse, open a product, add to cart, check the cart, reach the last safe step before payment.

Every step checks the **result**, not just that the page opened: the cart count rose, the name matches, the total is right, the API succeeded. A journey needing a blocked action (pay, delete) stops before it, and the report states how far it was tested.

### Phase B: negative flows (does it fail properly?)
| Test | Expected |
| :--- | :--- |
| Empty required fields, wrong format | Clear message, nothing submitted |
| Wrong login | Rejected, with no account details revealed |
| Logged-in page without a session, or after logout | Sent to login |
| Missing page or bad ID in a URL | Proper error page |
| Server rejects an action | The user is told, with no false success message |

### Phase C: edge cases (what happens at the limits?)
| Test | Looks for |
| :--- | :--- |
| Minimum, maximum and just past maximum length | Cut-off text, crashes |
| Zero, negative, huge and decimal quantities | Wrong totals, accepted nonsense |
| Special characters, Unicode, emoji | Broken display, corrupted data |
| Double click, double submit | Duplicate records |
| Back, forward and refresh mid-flow | Lost or repeated data |
| Add then remove, empty states, last page of a list | Wrong counts, dead ends |

### Phase D: other techniques
| Technique | Looks for |
| :--- | :--- |
| Consistency across pages | Same value differing between pages |
| Comparing similar pages (vectors) | The one page that behaves differently |
| State transitions (graph) | Illegal jumps, skipped steps, irreversible actions |
| Network versus screen | Success shown after an API failure, unreported errors |
| Decision tables | Combinations of filters and options |
| Links and assets | Broken links, images, downloads |
| Layout and responsive | Overlaps, off-screen content, phone width |
| Accessibility | Missing names, labels, keyboard access |
| Performance | Slow pages and API calls, against a stated limit |
| Basic security checks | Script injection reflected on the page, IDs in URLs exposing others' data |
| Exploratory (LLM) | Unusual paths chosen from the coverage gaps |

### Safety limits
- Only the allowed host is visited. Delete, buy and pay stay blocked unless the profile allows them.
- Phases A and the read-only checks in D may run anywhere.
- **Phases B and C, and anything that submits data or tampers with URLs, run only when the profile says `test`,** because they create junk data. On production they are skipped and listed as not covered.
- Security checks are basic and are only for sites you own or may test. They are not a penetration test.
- Agents don't solve CAPTCHAs. A challenge is reported as a coverage gap.

---

## 6. Confirm: no false alarms

A suspected problem counts only after it **happens again in a clean session**.

| Status | Meaning |
| :--- | :--- |
| Confirmed | Reproduced, with evidence |
| Intermittent | Happened sometimes, with the rate given |
| Needs review | Depends on an inferred expectation or human judgment |
| Dismissed | Didn't reproduce, kept in the log and not in the bug list |

---

## 7. Document

Everything is written to the site's dated report folder.

| File | Contents |
| :--- | :--- |
| `qa_report.md` | Verdict, summary, top risks, what was not covered |
| `site_understanding.md` | What the agents understood about the site |
| `test_plan.md` | What was planned, in what priority, and why |
| `test_execution.md` / `.csv` | Every test case: steps, expected, actual, status, evidence |
| `bugs/BUG-001.md` | One file per bug |
| `requirement_gaps.md` | Where the site doesn't meet requirements |
| `traceability.csv` | Requirement to test to result |
| `observations.md` | Not bugs, but worth a look: usability and inconsistency |
| `playwright/` | Regression tests, including one for each confirmed bug |

**Each bug report contains:** ID, title, severity, priority, status, page, environment, preconditions, steps to reproduce, expected, actual, why it's expected (requirement or rule), screenshot, network and console evidence, and reproduction rate.

| Severity | Meaning |
| :--- | :--- |
| Critical | Blocks a P0 flow, loses data, or exposes data |
| High | A main feature is broken, with no workaround |
| Medium | A feature is wrong, with a workaround |
| Low | Cosmetic or minor |

**Every test ends as pass, fail, blocked or not run,** so gaps stay visible and can't look like passes.

---

## 8. Learn across runs

Results return to the database. The next run:
- Compares with the last run: new bugs, fixed bugs, regressions, changed pages.
- Goes to changed and risky areas first, and skips what's already covered and unchanged.
- Re-checks open bugs.

---

## 9. Build order

| # | Build | Done when |
| :--- | :--- | :--- |
| 1 | **Bug benchmark:** plant 20 or more realistic bugs across flows, negative and edge cases, plus a requirements file | A score exists: bugs caught and false alarms, starting near zero |
| 2 | **Richer data** | Page text, values and API traffic stored, with no secrets |
| 3 | **Site model** | `site_understanding.md` is correct for the benchmark and a real site |
| 4 | **Requirements input** and the **test plan** | Plan puts the right flows first |
| 5 | **Phase A: journeys** with result checks | Planted flow bugs caught |
| 6 | **Confirmation and bug reports** | Each bug reproduces and has full evidence |
| 7 | **Phase B: negative** | Planted negative bugs caught |
| 8 | **Phase C: edge cases** | Planted edge bugs caught |
| 9 | **Phase D: other techniques**, one at a time | Each raises the score, or is dropped |
| 10 | **Learning across runs** | Second run finds new areas and re-checks old bugs |

The bug benchmark comes first because it is the only way to tell whether each technique finds more bugs. A technique that adds no catches, or adds false alarms, doesn't stay.

---

## 10. Known limits

- **Missed bugs are always possible.** The report states coverage. It never says the site is bug-free.
- **Business logic without requirements** can only be flagged for review, because the agents can't know what the business intended.
- **The local LLM is slow** (about 24 seconds per call), so its use is limited to the site model, requirements and judgment calls. Execution stays deterministic where possible.
- **Payment, email and SMS steps** can't be completed end to end unless a test mode or test inbox is provided.
