# Persistent Exploration Agent Storage Architecture Audit (Stage 1)

> **Document Status**: Complete Read-Only Audit Report  
> **Target Subsystem**: `browser_use/knowledge` and `browser_use/exploration`  
> **Audit Date**: 2026-10-28  
> **Scope**: Stage 1 Read-Only Architecture, Schema, and Data Integrity Audit  
> **Auditor**: Antigravity Autonomous Coding Agent (DeepMind)

---

## 1. Executive Summary

This document presents a comprehensive, read-only architectural audit of the persistent storage subsystem in `browser-kernal/browser_use`. Across the preceding nine development phases, the subsystem evolved from an ephemeral browser agent into a persistent, multi-run exploration engine equipped with SQLite WAL persistence, filesystem snapshot storage, graph pathfinding, vector retrieval, and deterministic safety controls.

Our upcoming milestone is to transition this foundation into a **reusable website intelligence store** consumed by:
1. **Automation Test-Development Agents** (generating Playwright/pytest suites from recorded transitions and stable locators)
2. **Manual Testing Agents** (exploring interactive application journeys, verifying edge cases, and logging repro steps)
3. **Analyzer Agents** (evaluating accessibility, security boundaries, performance bottlenecks, and form validation logic)
4. **Future Testing and Analysis Agents** (regression diffing, mutation analysis, defect triage)

### Key Audit Findings:
- **Strengths**: 
  - The SQLite storage engine correctly implements WAL mode (`PRAGMA journal_mode = WAL`) and foreign key constraints (`PRAGMA foreign_keys = ON`), providing process crash resilience and sub-millisecond atomic transactions.
  - Large observation artifacts (DOM dumps, accessibility trees, form structures) are properly decoupled from SQLite and stored on the filesystem under `data/knowledge/snapshots/`.
  - Offline dataset export via `ObservationDataset.load_from_json()` enables zero-browser downstream agent ingestion.
- **Critical Architectural Defects (P0)**:
  - **100% Unlinked Transitions**: Every recorded transition in the production database (119 of 119 rows) has `target_element_id = NULL`. Element indices dispatched by the LLM (`{"index": 93}`) were never mapped back to normalized element rows during transition recording.
  - **Plaintext Credential Leakage**: Sensitive passwords (e.g., `'secret_sauce'`, user passwords) were persisted in plaintext inside `action_transitions.action_params_json` because the redaction logic only checked dictionary key names (e.g., `'password'`), whereas Browser Use actions store inputs under the key `'text'`.
  - **Canonical Identity Truncated in Export**: In `knowledge/store.py:850-865`, `export_observation_dataset()` instantiates `PageState` without passing `canonical_id`, `canonical_fingerprint`, or `ui_context_json`. Consequently, all 32 exported dataset files emit `null` for these critical identity fields.
- **Major Gaps (P1–P2)**:
  - **Cross-Website Graph Contamination**: `action_transitions` lacks a `website_id` foreign key. Transitions link states across distinct origins (e.g., SauceDemo $\to$ SauceLabs), producing dangling foreign keys in exported datasets.
  - **Ad-Hoc Schema Versioning**: The database version is permanently stuck at `version = 1`. Phases 4–6 added 15+ columns via dynamic runtime `PRAGMA table_info` checks within `init_database()` rather than versioned, reversible migration files.
  - **Missing Test & Quality Entities**: No tables exist for Test Cases, Requirements, Test Executions, Defects, or Locator Verification Histories. Downstream QA agents currently lack schema support for test intelligence.

---

## 2. Actual Repository Structure

A physical inspection of the repository reveals the actual layout of the knowledge, exploration, and data subsystems:

```
browser_use/
├── knowledge/                         # Knowledge persistence and retrieval subsystem
│   ├── __init__.py                    # Module exports (causes circular import if imported directly)
│   ├── db.py                          # DatabaseManager, CURRENT_SCHEMA_VERSION=1, SCHEMA_V1, dynamic migrations
│   ├── graph.py                       # ActionGraph BFS pathfinder, scoring, and reachability traversal
│   ├── report.py                      # Markdown intelligence report generator from ObservationDataset
│   ├── retriever.py                   # HybridRAGRetriever (Exact route + Vector + Lexical + Graph)
│   ├── snapshot.py                    # SnapshotStorage, sanitize_dict_data, content hashing
│   ├── store.py                       # WebsiteKnowledgeStore unified facade (CRUD, exports, vector hooks)
│   ├── vector.py                      # LocalEmbeddingEngine, VectorIndex (SQLite JSON-based cosine search)
│   ├── views.py                       # Pydantic v2 data contracts: WebsiteIdentity, PageState, SnapshotData, etc.
│   └── tests/                         # Unit tests (isolated using tempfile.TemporaryDirectory)
│       ├── test_action_graph.py
│       ├── test_e2e_persistent_exploration.py
│       ├── test_hybrid_retriever.py
│       ├── test_knowledge_store.py
│       ├── test_observation_dataset.py
│       └── test_vector_index.py
│
├── exploration/                       # Exploration orchestration and safety subsystems
│   ├── adapter.py                     # PersistentExplorationAgent orchestrator & multi_act wrapper
│   ├── agent.py                       # Legacy exploration agent wrappers
│   ├── planner.py                     # ExplorationPlanner (unvisited frontier queue & LLM arbitration)
│   ├── precommit.py                   # PreCommitNavigationEnforcer (CDP navigation interception)
│   ├── preconditions.py               # ReplayPreconditions, PreconditionValidator, element extractors
│   ├── prompts/                       # System prompts for exploration mode
│   ├── replay.py                      # WorkflowReplayService (precondition checking & path execution)
│   ├── runner.py                      # ExplorationRunner (step transition ingestion, metric aggregation)
│   ├── safety.py                      # ExplorationSafetyGate, DomainPolicyConfig (fail-closed boundaries)
│   ├── state_engine.py                # StateEngine (DOM landmark extraction, interactive element parser)
│   ├── state_identity.py              # CanonicalStateIdentityBuilder, UIContext, StateEquivalenceEvaluator
│   ├── validator.py                   # OutcomeValidator, fine-grained validation rules, evidence redaction
│   ├── views.py                       # ExplorationConfig, ExplorationDecision, ActionAttempt, ValidationResult
│   └── tests/                         # Verification suites (Phase 1 through Phase 9)
│
├── data/
│   ├── browser/                       # Chrome profiles, downloads, trace recordings
│   └── knowledge/                     # Active production knowledge store
│       ├── knowledge.db               # SQLite database file (WAL mode)
│       ├── knowledge.db-shm           # SQLite shared-memory index
│       ├── knowledge.db-wal           # SQLite write-ahead log
│       ├── datasets/                  # 32 exported ObservationDataset JSON and Markdown files
│       └── snapshots/                 # 6 website subdirectories containing 74 state JSON snapshots
│
├── run_exploration.py                 # CLI entry point for interactive and automated exploration
├── run_release_checks.py              # Phase 8 release verification gate (175 tests across 6 tiers)
└── inspectDB.py                       # Minimal ad-hoc database inspection script
```

---

## 3. Storage Inventory

### 3.1 SQLite Tables, Columns, Constraints, and Indexes

The physical database schema in `data/knowledge/knowledge.db` was inspected directly via read-only PRAGMA queries. It comprises 8 tables:

```mermaid
erDiagram
    WEBSITES ||--o{ PAGE_STATES : contains
    WEBSITES ||--o{ EXPLORATION_RUNS : tracks
    WEBSITES ||--o{ STATE_EMBEDDINGS : scopes
    PAGE_STATES ||--o{ ELEMENTS : contains
    PAGE_STATES ||--o{ ACTION_TRANSITIONS : source
    PAGE_STATES ||--o{ ACTION_TRANSITIONS : target
    ACTION_TRANSITIONS ||--o{ VALIDATION_ATTEMPTS : validates
    EXPLORATION_RUNS ||--o{ VALIDATION_ATTEMPTS : provenance

    WEBSITES {
        TEXT id PK
        TEXT domain
        TEXT origin
        TEXT environment
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    PAGE_STATES {
        TEXT id PK
        TEXT website_id FK
        TEXT url_route
        TEXT url_full
        TEXT title
        TEXT structural_hash
        TEXT content_hash
        TEXT snapshot_path
        TIMESTAMP created_at
        TIMESTAMP last_seen_at
        INTEGER visit_count
        TEXT canonical_id
        TEXT canonical_fingerprint
        TEXT ui_context_json
    }

    ELEMENTS {
        TEXT id PK
        TEXT state_id FK
        TEXT tag_name
        TEXT role
        TEXT ax_name
        TEXT text_content
        TEXT selector_candidates_json
        TEXT attributes_json
        BOOLEAN is_interactive
        TEXT bounding_box_json
    }

    ACTION_TRANSITIONS {
        TEXT id PK
        TEXT source_state_id FK
        TEXT target_state_id FK
        TEXT action_type
        TEXT action_params_json
        TEXT target_element_id FK
        TEXT tab_id
        TEXT target_tab_id
        TEXT validation_status
        INTEGER success_count
        INTEGER failure_count
        TEXT last_error
        TEXT preconditions_json
        TEXT precondition_status
        TEXT expected_outcome
        TIMESTAMP created_at
        TIMESTAMP last_tested_at
    }

    EXPLORATION_RUNS {
        TEXT id PK
        TEXT website_id FK
        TEXT task
        TIMESTAMP start_time
        TIMESTAMP end_time
        INTEGER discovered_states_count
        INTEGER reused_transitions_count
        INTEGER failed_actions_count
        TEXT status
        INTEGER total_action_attempts
        INTEGER blocked_actions_count
        INTEGER browser_execution_failures_count
        INTEGER unverified_actions_count
        INTEGER observed_state_changes_count
        INTEGER verified_outcomes_count
        INTEGER contradicted_outcomes_count
        INTEGER inconclusive_validations_count
        INTEGER deferred_actions_count
    }

    VALIDATION_ATTEMPTS {
        TEXT id PK
        TEXT transition_id FK
        TEXT run_id FK
        TIMESTAMP tested_at
        BOOLEAN success
        TEXT observed_state_id
        TEXT error_message
        TEXT outcome
        TEXT rule_name
        TEXT evidence_json
        TEXT rationale
        TEXT attempt_id
        TEXT action_type
        TEXT source_state_id
        TEXT target_state_id
    }

    STATE_EMBEDDINGS {
        TEXT state_id PK, FK
        TEXT website_id
        TEXT content_hash
        TEXT text_repr
        TEXT embedding_json
    }

    SCHEMA_VERSION {
        INTEGER version PK
        TIMESTAMP applied_at
    }
```

#### Detailed Table Specifications

| Table Name | Physical Row Count | Primary Key | Foreign Keys | Unique Constraints | Indexes |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `schema_version` | 1 | `version` (INTEGER) | None | None | None |
| `websites` | 6 | `id` (TEXT) | None | `(origin, environment)` | `sqlite_autoindex_websites_1`, `sqlite_autoindex_websites_2` |
| `page_states` | 74 | `id` (TEXT) | `website_id` $\to$ `websites(id)` ON DELETE CASCADE | `(website_id, structural_hash)` | `idx_states_site_route`, `idx_states_struct_hash`, `idx_states_canonical` |
| `elements` | 3,884 | `id` (TEXT) | `state_id` $\to$ `page_states(id)` ON DELETE CASCADE | None | `idx_elements_state`, `idx_elements_role_name` |
| `action_transitions` | 119 | `id` (TEXT) | `source_state_id` $\to$ `page_states(id)` ON DELETE CASCADE<br>`target_state_id` $\to$ `page_states(id)` ON DELETE SET NULL<br>`target_element_id` $\to$ `elements(id)` ON DELETE SET NULL | None (app enforces source+action+params) | `idx_transitions_src`, `idx_transitions_target`, `idx_transitions_action` |
| `exploration_runs` | 27 | `id` (TEXT) | `website_id` $\to$ `websites(id)` ON DELETE CASCADE | None | None |
| `validation_attempts` | 115 | `id` (TEXT) | `transition_id` $\to$ `action_transitions(id)` ON DELETE CASCADE<br>`run_id` $\to$ `exploration_runs(id)` ON DELETE SET NULL | None | `idx_validation_trans`, `idx_validation_run`, `idx_validation_outcome` |
| `state_embeddings` | 0 | `state_id` (TEXT) | `state_id` $\to$ `page_states(id)` ON DELETE CASCADE | None | `idx_embeddings_site` |

### 3.2 Migration Versions and Migration Behavior

1. **Current Schema Version Tracking**:
   - `schema_version` table contains exactly one row: `version = 1`, applied on `2026-10-25 14:50:24`.
   - `CURRENT_SCHEMA_VERSION` in `knowledge/db.py` is hardcoded to `1`.
2. **Migration Mechanism**:
   - Rather than executing discrete `.sql` migration files, `DatabaseManager.init_database()` inspects `PRAGMA table_info` on every startup and executes conditional `ALTER TABLE ... ADD COLUMN` statements.
   - 15 columns were added dynamically in this manner:
     - `action_transitions`: `tab_id`, `target_tab_id`, `precondition_status`
     - `validation_attempts`: `outcome`, `rule_name`, `evidence_json`, `rationale`, `attempt_id`, `action_type`, `source_state_id`, `target_state_id`
     - `exploration_runs`: `total_action_attempts`, `blocked_actions_count`, `browser_execution_failures_count`, `unverified_actions_count`, `observed_state_changes_count`, `verified_outcomes_count`, `contradicted_outcomes_count`, `inconclusive_validations_count`, `deferred_actions_count`
     - `page_states`: `canonical_id`, `canonical_fingerprint`, `ui_context_json`
3. **Rollback & Verification**:
   - SQLite does not support `ALTER TABLE DROP COLUMN` gracefully across older versions. No down-migrations exist.
   - If an `ALTER TABLE` fails midway, the database connection is rolled back, but there is no audit log of which migrations were applied.

### 3.3 Current Entity Identifiers and Canonical State Fingerprints

- **Website Identity**: UUID4 string. Uniqueness is governed by `(origin, environment)` where origin is normalized as `{scheme}://{netloc}` without trailing slash.
- **Page State Identity**:
  - `id`: UUID4 string assigned per observation event.
  - `structural_hash`: In Phase 1–5, computed as SHA256 of landmark names, URL, and title. In Phase 6, points to `CanonicalStateIdentity.canonical_id`.
  - `canonical_id`: Grounded in `CanonicalStateIdentityBuilder.build()`, synthesizing:
    $$\text{canonical\_id} = \text{SHA256}(\text{DOMAIN} \mid \text{ROUTE} \mid \text{TITLE} \mid \text{LANDMARKS} \mid \text{UI\_CONTEXT\_HASH} \mid \text{ELEM\_SIGNATURES})$$
  - `canonical_fingerprint`: 16-character truncation of `canonical_id`.
  - `content_hash`: SHA256 of full snapshot JSON excluding timestamps.

### 3.4 Element and Locator Data Currently Captured

- **Storage**: `elements` table stores 3,884 normalized elements.
- **Columns**: `tag_name`, `role`, `ax_name`, `text_content`, `selector_candidates_json`, `attributes_json`, `is_interactive`, `bounding_box_json`.
- **Locator Candidates Captured**: CSS selectors, XPath strings, and accessibility-name-based selectors. Example from database:
  ```json
  ["#user-name", "input[name=\"user-name\"]", "input[aria-label=\"Username\"]", "html/body/div/div/div[2]/div[1]/div/div/form/div[1]/input"]
  ```
- **Limitations**:
  - Element IDs are formed as `{state_id}_{raw_elem_id}`. If the element lacks an HTML `id`, `raw_elem_id` is a random UUID.
  - No semantic identity exists across multiple visits to the same page.
  - No selector validation history or flakiness metric is recorded per locator candidate.

### 3.5 Action Transitions and Transition Attempts

- **`action_transitions`**: 119 records linking `source_state_id` to `target_state_id`.
- **Deduplication Key**: `(source_state_id, action_type, action_params_json, target_state_id)`.
- **Counters**: Tracks cumulative `success_count` and `failure_count`.
- **Attempt Storage**: Detailed per-step validation attempts are persisted in `validation_attempts` (115 rows).

### 3.6 Validation Results and Status Semantics

Two validation enums exist in the codebase:
1. `ValidationStatus` (in `knowledge/views.py`):
   - `VALIDATED`: Action succeeded and outcome was confirmed.
   - `UNCERTAIN`: Action completed in browser, but post-state evidence is unverified or ambiguous.
   - `STALE`: Previously valid transition failed upon live replay.
   - `FAILED`: Action execution raised an exception or outcome was contradicted.
2. `ValidationOutcome` (in `exploration/views.py`):
   - `NOT_ATTEMPTED`, `EXECUTION_FAILED`, `EXECUTED_UNVERIFIED`, `STATE_CHANGED`, `OUTCOME_SUPPORTED`, `OUTCOME_CONTRADICTED`, `VALIDATION_INCONCLUSIVE`.

### 3.7 Observation Snapshots and Artifact References

- **Snapshots**: 74 JSON files on disk under `data/knowledge/snapshots/{website_id}/{state_id}.json`.
- **Payload**: Full interactive element list, form structures, landmarks, browser errors, console logs, tabs, and content hash.
- **Screenshots**: `screenshot_path` is present as a column on `page_states` and `SnapshotData`, but in all 74 stored snapshots it is `null`.

### 3.8 Run Lifecycle and Recovery Behavior

- **Lifecycle**: `start_run()` inserts row with `status = 'running'`. `finish_run()` updates status to `'completed'` or `'failed'`, along with operational metric counters.
- **Crash Recovery**: If the process terminates abruptly (e.g. SIGINT, crash, timeout), SQLite WAL guarantees committed steps 1 through $N-1$ are preserved, but the run remains permanently in `status = 'running'`.

### 3.9 Dataset Export Format and Schema Version

- **Exported Formats**: Versioned JSON (`ObservationDataset`, `schema_version = '2.0'`) and formatted Markdown report.
- **Export Directory**: `data/knowledge/datasets/` contains 32 datasets (JSON + Markdown pairs).
- **Export Scoping**: Explicit `website_id_or_domain` parameter supported; falls back to the most recently updated website if omitted.

### 3.10 Vector and Lexical Retrieval Indexes

- **Vector Storage**: Stored in `state_embeddings` (state ID, website ID, content hash, text representation, embedding vector JSON). Currently 0 rows populated in production database.
- **Retrieval Engine**: `HybridRAGRetriever` combines exact URL matching, SQLite `LIKE` keyword search, vector similarity (when enabled), and NetworkX/ActionGraph BFS pathfinding.

---

## 4. Existing Data Flow

The operational data flow follows an Observe $\to$ Plan $\to$ Act $\to$ Validate $\to$ Ingest cycle:

```mermaid
flowchart TD
    subgraph Browser_Session [Browser Runtime]
        DOM[Live DOM & Accessibility Tree]
        ACT[Action Dispatch / Playwright]
        CDP[CDP Navigation Events]
    end

    subgraph State_Engine [State Identification]
        EXT[Element & Landmark Extractor]
        CANON[Canonical State Identity Builder]
    end

    subgraph Safety_Gate [Execution Safety Gate]
        POL[Domain & Action Policy]
        PRE[Pre-Commit CDP Interceptor]
    end

    subgraph Validation_Subsystem [Outcome Validation]
        OV[OutcomeValidator]
        EVID[Observable Evidence Diff]
    end

    subgraph Persistence_Subsystem [Knowledge Store]
        DB[(SQLite WAL: knowledge.db)]
        FS[(Filesystem: /snapshots/)]
        EXP[ObservationDataset Export]
    end

    DOM --> EXT
    EXT --> CANON
    CANON --> DB
    CANON --> FS

    CANON --> Safety_Gate
    POL --> ACT
    PRE -. Blocks navigation .-> ACT

    ACT --> DOM
    DOM --> EVID
    EVID --> OV
    OV --> DB
    DB --> EXP
```

---

## 5. Integrity Findings Ranked P0–P3

Every finding in this section is grounded in code and database evidence from `data/knowledge/knowledge.db` and the Python implementation.

```
Integrity Findings Summary:
  ├── P0 (Critical): 3 Confirmed
  ├── P1 (Major):    5 Confirmed
  ├── P2 (Moderate): 5 Confirmed
  └── P3 (Minor):    4 Confirmed
```

### 5.1 P0 Findings (Critical Data Loss, Security, or Corruption Risks)

#### [P0-1] Missing Target Element IDs on 100% of Recorded Action Transitions (Confirmed)
- **Evidence**: A SQL query across the production database returns:
  `SELECT COUNT(*), COUNT(target_element_id) FROM action_transitions` $\to$ **119 total, 0 with target_element_id**.
- **Root Cause**: In `exploration/adapter.py:752`, `exploration_step_end` invokes:
  ```python
  self.runner.record_step_transition(
      before_state=step_source_state,
      action_type=action_type,
      action_params=safe_action_params,
      after_state=after_state_to_record,
      is_success=is_success,
      error_message=error_msg,
      ...
      # target_metadata is NOT passed!
  )
  ```
  In `exploration/runner.py:202`, the fallback logic only checks for `'selector'` or `'ax_name'` in `action_params`. Browser Use action models generate `{"index": 93, "text": "foo"}`. Because `'index'` was not resolved back to the element map, `resolved_target_meta` was always empty, and `target_element_id` was written as `NULL` on every single row.
- **Impact**: Automation test-development agents cannot associate transitions with specific UI controls; replay cannot ground locators to elements.

#### [P0-2] Plaintext Credential and Sensitive Data Persistence in Action Parameters (Confirmed)
- **Evidence**: `SELECT id, action_params_json FROM action_transitions WHERE action_params_json LIKE '%secret_sauce%'` returned **6 transitions containing plaintext credentials**:
  - `{"index": 93, "text": "secret_sauce"}`
  - `{"index": 416, "text": "secret_sauce"}`
  - Summary done messages containing `"Username: standard_user \n Password: secret_sauce"`.
- **Root Cause**: `sanitize_dict_data()` in `knowledge/snapshot.py` inspects dictionary keys for words like `'password'`, `'secret'`, `'token'`. However, Playwright `input_text` actions store the input string under the key `'text'`. Because `'text'` is not a sensitive key name, the secret value bypassed sanitization entirely.
- **Impact**: Violates security boundaries; sensitive user passwords enter persistent SQLite storage and exported datasets.

#### [P0-3] Canonical State Identity and UI Context Omitted from Observation Dataset Exports (Confirmed)
- **Evidence**: All 32 exported files in `data/knowledge/datasets/` contain:
  ```json
  "canonical_id": null,
  "canonical_fingerprint": null,
  "ui_context_json": null
  ```
- **Root Cause**: In `knowledge/store.py:850-865`, `export_observation_dataset()` constructs `PageState` models from SQL rows without mapping `canonical_id`, `canonical_fingerprint`, or `ui_context_json`:
  ```python
  page_states.append(
      PageState(
          id=r['id'],
          website_id=r['website_id'],
          url_route=r['url_route'],
          url_full=r['url_full'],
          title=r['title'],
          structural_hash=r['structural_hash'],
          content_hash=r['content_hash'],
          snapshot_path=r['snapshot_path'],
          created_at=r['created_at'],
          last_seen_at=r['last_seen_at'],
          visit_count=r['visit_count'],
          # canonical_id, canonical_fingerprint, ui_context_json OMITTED!
      )
  )
  ```
- **Impact**: Downstream QA analysis agents reading exported dataset JSON files cannot use canonical identity to group equivalent pages.

---

### 5.2 P1 Findings (Major Architecture & State Mismatches)

#### [P1-1] Cross-Website Transitions Producing Dangling Foreign Target States (Confirmed)
- **Evidence**: SQL inspection reveals 2 cross-website transitions in `action_transitions`:
  1. `0cd9bed6-651c...`: Source `b4048a5e...` (SauceDemo) $\to$ Target `49b4ee48...` (SauceLabs)
  2. `5f522de1-d771...`: Source `eafdbb14...` (TestAutomationPractice) $\to$ Target `4c038732...` (PavanTestingTools)
- **Root Cause**: `action_transitions` lacks a `website_id` column. When navigation spans domains, the transition is recorded linking `source_state_id` to `target_state_id` across different websites.
- **Impact**: When exporting a dataset for SauceDemo, `export_observation_dataset` scopes `page_states` to `website_id = ?`, but includes all transitions where `source_state_id IN (site_states)`. The exported dataset for SauceDemo contains transition `0cd9bed6...` whose `target_state_id` does NOT exist in the dataset's `page_states` array (verified: 1 dangling pointer).

#### [P1-2] Contradictory Status vs. Success Count Inconsistency (Confirmed)
- **Evidence**: Transition `aa9760e8-7d58-407d-a8d5-34c3e5fce5ab` has:
  `validation_status = 'failed'`, `success_count = 1`, `failure_count = 0`.
- **Root Cause**: In `runner.py:151`, `is_success` reflects whether the Playwright browser tool executed without throwing. When `validation_result.outcome` is `EXECUTION_FAILED`, `transition_val_status` is set to `'failed'`. However, `store.record_action_transition` increments `success_count` by `(1 if is_success else 0)`. When `is_success` is True but `transition_val_status` is `'failed'`, `success_count` is incremented while status is recorded as `'failed'`.
- **Impact**: Corrupts path scoring in `ActionGraph.score_path()`, which relies on `success_count / (success_count + failure_count)`.

#### [P1-3] Interrupted and Crashed Runs Left Indefinitely in 'running' State (Confirmed)
- **Evidence**: 4 out of 27 exploration runs in `exploration_runs` remain in `status = 'running'` with `end_time = NULL` (`fa2a673d...`, `f44d253f...`, `8ab60738...`, etc.).
- **Root Cause**: If the process receives SIGINT, crashes, or terminates unexpectedly, `PersistentExplorationAgent.cleanup()` does not invoke `runner.finish_run(status='interrupted')`.
- **Impact**: Downstream query tools cannot distinguish currently executing runs from orphaned, crashed runs.

#### [P1-4] Conflation of Browser Execution with Precondition Satisfaction (Confirmed)
- **Evidence**: In `action_transitions`, 86 transitions have:
  `precondition_status = 'preconditions_satisfied'`, but `validation_status = 'uncertain'`.
- **Root Cause**: In `runner.py:246`:
  ```python
  precondition_status = 'preconditions_satisfied' if is_success else 'unverified'
  ```
  `is_success` merely denotes that the browser command did not throw an exception. Preconditions were never evaluated prior to action dispatch; they were generated post-hoc and automatically stamped as satisfied.
- **Impact**: Erroneously marks untested actions as having verified preconditions.

#### [P1-5] Validation Attempts Completely Excluded from Dataset Exports (Confirmed)
- **Evidence**: `ObservationDataset` in `knowledge/views.py` contains fields for `website`, `runs`, `page_states`, `elements`, `transitions`, `snapshots`, and `summary`. It does NOT have a field for `validation_attempts`.
- **Root Cause**: `validation_attempts` table was added in Phase 5, but `ObservationDataset` was not updated to serialize validation attempt records.
- **Impact**: Downstream test generation agents have zero visibility into outcome assertions, evidence JSON, or validation failure rationales.

---

### 5.3 P2 Findings (Moderate Integrity, Redundancy, or Coupling Issues)

#### [P2-1] Page State Duplication from URL Query Jitter and Title Loading (Confirmed)
- **Evidence**: In `page_states`, the root route (`/`) of SauceDemo has **8 separate rows** (`d462fe52...`, `8571acfd...`, `03b62919...`, `c0d38712...`, `199f0a4a...`, `477496be...`, `8fa96479...`, `31ee64d2...`).
- **Root Cause**: The database unique constraint is `UNIQUE(website_id, structural_hash)`. Before Phase 6, `structural_hash` included volatile query parameters (`?utm_source=chatgpt.com`) and page title changes during initial load. Even after Phase 6, existing duplicates were never merged.
- **Impact**: Fragmented knowledge graph; transitions originate from multiple disparate state IDs representing the same page.

#### [P2-2] Unstable Element Identifiers Dependent on Random UUIDs (Confirmed)
- **Evidence**: In `knowledge/store.py:286-287`:
  ```python
  raw_elem_id = elem.get('id') or str(uuid4())
  elem_id = f"{state_id}_{raw_elem_id}" ...
  ```
- **Root Cause**: When an HTML element lacks an `id` attribute, a random UUID4 is assigned. Every new visit that produces a new `state_id` generates completely new element IDs for the identical button.
- **Impact**: No stable identifier exists for automation test generation agents to track an element across sessions.

#### [P2-3] Circular Import Between Knowledge and Exploration Subsystems (Confirmed)
- **Evidence**: Running `pytest -o pythonpath=.. knowledge/tests/test_action_graph.py` fails during collection with:
  `ImportError: cannot import name 'WebsiteKnowledgeStore' from partially initialized module 'browser_use.knowledge.store' (most likely due to a circular import)`.
- **Root Cause**: `knowledge/__init__.py` imports `retriever.py` $\to$ imports `store.py` $\to$ imports `exploration.state_identity` $\to$ imports `exploration/__init__.py` $\to$ imports `adapter.py` $\to$ imports `planner.py` $\to$ imports `state_engine.py` $\to$ imports `knowledge.store.WebsiteKnowledgeStore`.
- **Impact**: Modules cannot be tested in isolation without importing `test_phase1_baseline.py` first to pre-populate Python's `sys.modules` cache.

#### [P2-4] Ad-Hoc Dynamic Schema Evolution Without Migration History (Confirmed)
- **Evidence**: `schema_version` contains only `version = 1`. 15 schema columns exist in SQLite that are absent from `SCHEMA_V1` in `knowledge/db.py`.
- **Root Cause**: Schema expansion was implemented via runtime `PRAGMA table_info` checks inside `DatabaseManager.init_database()` rather than numbered migration steps.
- **Impact**: Cannot verify database schema version programmatically; no rollback mechanism exists for failed migrations.

#### [P2-5] Unpopulated Vector Index in Production Knowledge Database (Confirmed)
- **Evidence**: `SELECT COUNT(*) FROM state_embeddings` returns **0 rows**.
- **Root Cause**: Vector embedding was disabled or failed silently during pilot runs (`try ... except Exception as e: logger.warning(...)` in `store.py:342`).
- **Impact**: Retrieval falls back exclusively to lexical search and graph traversal; vector similarity is completely inactive in production data.

---

### 5.4 P3 Findings (Minor Inconsistencies & Cosmetic Gaps)

#### [P3-1] 5 Legacy Page States Missing Canonical Identifiers (Confirmed)
- **Evidence**: 5 page states created on 2026-10-25 have `canonical_id = NULL` and `canonical_fingerprint = NULL`.
- **Root Cause**: Records created prior to Phase 6 deployment were never backfilled.
- **Impact**: Queries filtering by `canonical_id` miss these 5 legacy states.

#### [P3-2] Empty DOM Snapshots on 4 Page States (Confirmed)
- **Evidence**: 4 snapshot files on disk (`c0d38712...`, `f4936f92...`, `11966602...`, `27c384e9...`) have empty `interactive_elements` and empty `landmarks`.
- **Root Cause**: Captured during intermediate redirects or before DOM content loaded.
- **Impact**: Snapshot payload contains no usable element or layout evidence.

#### [P3-3] Zero Stored Screenshots Across All 74 Snapshots (Confirmed)
- **Evidence**: All 74 snapshots on disk have `"screenshot_path": null`.
- **Root Cause**: Exploration defaults to `include_screenshot=False` to minimize memory and latency.
- **Impact**: Downstream visual testing agents cannot inspect screenshots from historical exploration runs.

#### [P3-4] O(N) In-Memory Python Deserialization for Vector Search (Confirmed)
- **Evidence**: `VectorIndex.query_states()` executes:
  ```python
  cur = conn.execute("SELECT state_id, embedding_json FROM state_embeddings WHERE website_id = ?")
  for row in cur.fetchall():
      emb = json.loads(row['embedding_json'])
      score = cosine_similarity(query_embedding, emb)
  ```
- **Root Cause**: Embeddings are stored as JSON strings rather than SQLite binary blobs or vector virtual tables.
- **Impact**: Fine for current volume ($< 1,000$ states), but scales linearly in memory and CPU time as state count increases.

---

## 6. Mapping of Existing Implementation to Proposed Architecture

| Logical Entity | Existing Implementation | Current Storage Location | Gap | Recommended Action |
| :--- | :--- | :--- | :--- | :--- |
| **Website / Environment** | `WebsiteIdentity` (`knowledge/views.py`) | SQLite `websites` table | Origin-only scope; no environment-specific base URL or auth profile tracking. | **Reuse `websites` table**. Add `metadata_json` for environment-specific configs and auth credentials. |
| **Route / Page Template** | Implicitly derived via `page_states.url_route` | SQLite `page_states(url_route)` | No first-class route template entity; parameterized routes (`/product/1`, `/product/2`) become duplicate states. | **Propose `route_templates` table**. Parameterize URL patterns and link states to template IDs. |
| **Canonical UI State** | `CanonicalStateIdentity` (`exploration/state_identity.py`) | SQLite `page_states(canonical_id)` | Deduplication key in SQLite remains `structural_hash` instead of `canonical_id`, causing duplicates. | **Update `page_states`**. Add unique constraint on `(website_id, canonical_id)` and backfill legacy rows. |
| **Observation / Run** | `ExplorationRun` (`knowledge/views.py`) | SQLite `exploration_runs` | Lacks run environment snapshot, agent configuration snapshot, and recovery timestamp. | **Reuse `exploration_runs`**. Add `config_json`, `interrupted_at`, and cleanup hooks for crashed runs. |
| **UI Element** | `ElementDescriptor` (`knowledge/views.py`) | SQLite `elements` table | Ephemeral UUIDs per visit; no persistent semantic identity across runs or DOM mutations. | **Propose `semantic_elements` entity**. Key elements by `(website_id, semantic_element_hash)` with locator references. |
| **Locator & Locator History** | Static `selector_candidates_json` in `elements` | SQLite `elements(selector_candidates_json)` | No locator verification history, stability scores, flakiness metrics, or repair tracking. | **Propose `locator_candidates` and `locator_validations` tables**. Track per-selector success/failure history. |
| **Action & Transition** | `ActionTransition` (`knowledge/views.py`) | SQLite `action_transitions` | 100% of rows have `target_element_id = NULL`; lacks `website_id`; plaintext password leakage. | **Reuse `action_transitions`**. Add `website_id` FK, backfill `target_element_id` using element index, redact input text. |
| **Transition Attempt** | `validation_attempts` (`knowledge/db.py`) | SQLite `validation_attempts` | Omitted from `ObservationDataset`; lacks FKs on source/target state columns. | **Reuse `validation_attempts`**. Include in `ObservationDataset` export and link FKs. |
| **Evidence Artifact** | `SnapshotData` (`knowledge/snapshot.py`) | Filesystem `data/knowledge/snapshots/*.json` | Screenshot paths are 100% null; no trace or HAR network recording links. | **Propose `artifact_references` table**. Index filesystem artifacts (DOM, screenshots, traces, HARs) uniformly. |
| **Requirement & Test Case** | None | Not implemented | Zero support for linking discovered workflows to requirements or test cases. | **Propose `requirements` and `test_cases` tables** in Stage 2 contracts. |
| **Test Execution & Defect** | None | Not implemented | Zero support for recording test execution runs, assertions, failure diffs, or bug reports. | **Propose `test_executions` and `defects` tables** in Stage 2 contracts. |
| **Typed Graph Relationship** | Hardcoded BFS in `ActionGraph` (`knowledge/graph.py`) | Derived dynamically from `action_transitions` | Relationships are untyped; traversal cannot distinguish functional transitions from navigational links. | **Propose `graph_edges` table** (or typed relationship view over `action_transitions`). |
| **Retrieval Index** | `VectorIndex` (`knowledge/vector.py`) + SQLite `LIKE` | SQLite `state_embeddings` (0 rows) | Vector table is unpopulated; pure Python linear scan over JSON arrays. | **Keep SQLite-backed storage**. Add binary BLOB format or sqlite-vec; populate during state ingestion. |

> [!NOTE]
> **No New Graph or Vector Database Needed**: Repository evidence confirms the total volume across 6 websites is 74 page states and 119 transitions. SQLite with WAL mode easily handles graphs of thousands of nodes and vector scans of hundreds of embeddings within $< 5\text{ ms}$. Introducing external infrastructure (Neo4j, Milvus, Pinecone) would add unwarranted operational complexity.

---

## 7. Proposed Stage 2 Contracts

The following stable contracts are proposed for implementation in Stage 2. They build additively on existing models and tables to guarantee backward compatibility.

### 7.1 Website & Environment Identity (`WebsiteRecord`)
- **Table**: `websites`
- **Fields**:
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `domain`: `TEXT`, Required, Normalized hostname (e.g., `www.saucedemo.com`).
  - `origin`: `TEXT`, Required, Protocol + host (e.g., `https://www.saucedemo.com`).
  - `environment`: `TEXT`, Required, Default `'production'` (e.g., `'staging'`, `'local'`).
  - `auth_profile_json`: `TEXT`, Optional, Default `'{}'`. Redacted auth requirements/cookies config.
  - `created_at`: `TIMESTAMP`, Required, UTC timestamp.
  - `updated_at`: `TIMESTAMP`, Required, UTC timestamp.
- **Constraints**: `UNIQUE(origin, environment)`.
- **Relationship**: Parent to `page_states`, `exploration_runs`, `route_templates`.

### 7.2 Route Template Identity (`RouteTemplateRecord`)
- **Table**: `route_templates` (New)
- **Fields**:
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `website_id`: `TEXT`, Required, Foreign Key $\to$ `websites(id)` ON DELETE CASCADE.
  - `pattern`: `TEXT`, Required, Parametric URL template (e.g., `/inventory-item.html?id=:id`).
  - `route_type`: `TEXT`, Required, Default `'page'` (`'page'`, `'modal'`, `'dialog'`, `'drawer'`).
  - `name`: `TEXT`, Optional, Human-readable name (e.g., `"Product Detail Page"`).
  - `discovered_at`: `TIMESTAMP`, Required, UTC timestamp.
- **Constraints**: `UNIQUE(website_id, pattern)`.

### 7.3 Canonical UI State Identity (`CanonicalStateRecord`)
- **Table**: `page_states`
- **Fields**:
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `website_id`: `TEXT`, Required, Foreign Key $\to$ `websites(id)` ON DELETE CASCADE.
  - `route_template_id`: `TEXT`, Optional, Foreign Key $\to$ `route_templates(id)` ON DELETE SET NULL.
  - `url_route`: `TEXT`, Required, Normalized path and non-volatile query.
  - `url_full`: `TEXT`, Required, Full canonical URL.
  - `title`: `TEXT`, Optional, Normalized title.
  - `canonical_id`: `TEXT`, Required, Deterministic 64-character SHA256 hex string.
  - `canonical_fingerprint`: `TEXT`, Required, 16-character prefix of `canonical_id`.
  - `structural_hash`: `TEXT`, Required, Backward-compatible alias for `canonical_id`.
  - `content_hash`: `TEXT`, Required, SHA256 of snapshot payload.
  - `ui_context_json`: `TEXT`, Required, Default `'{}'`, Serialized `UIContext` (dialogs, menus, tabs).
  - `snapshot_path`: `TEXT`, Optional, Relative or absolute filesystem path.
  - `visit_count`: `INTEGER`, Required, Default `1`.
  - `created_at`: `TIMESTAMP`, Required, UTC timestamp.
  - `last_seen_at`: `TIMESTAMP`, Required, UTC timestamp.
- **Constraints**: `UNIQUE(website_id, canonical_id)`.

### 7.4 Semantic UI Element Identity (`SemanticElementRecord`)
- **Table**: `semantic_elements` (New)
- **Fields**:
  - `id`: `TEXT`, Required, Primary Key (`sem_elem_{hash}`).
  - `website_id`: `TEXT`, Required, Foreign Key $\to$ `websites(id)` ON DELETE CASCADE.
  - `canonical_state_id`: `TEXT`, Required, Foreign Key $\to$ `page_states(id)` ON DELETE CASCADE.
  - `semantic_tag`: `TEXT`, Required (e.g., `'button'`, `'input'`, `'select'`).
  - `semantic_role`: `TEXT`, Optional (e.g., `'button'`, `'textbox'`, `'combobox'`).
  - `accessible_name`: `TEXT`, Optional, Stripped accessibility label.
  - `element_purpose`: `TEXT`, Optional (e.g., `'submit_login'`, `'add_to_cart'`, `'open_menu'`).
  - `best_locator_id`: `TEXT`, Optional, Foreign Key to top-ranked locator candidate.
  - `is_interactive`: `BOOLEAN`, Required, Default `1`.
  - `created_at`: `TIMESTAMP`, Required, UTC timestamp.
- **Constraints**: `UNIQUE(canonical_state_id, semantic_role, accessible_name)`.

### 7.5 Locator Candidates & Validation History (`LocatorRecord` & `LocatorValidationRecord`)
- **Table**: `locator_candidates` (New)
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `element_id`: `TEXT`, Required, Foreign Key $\to$ `semantic_elements(id)` ON DELETE CASCADE.
  - `locator_type`: `TEXT`, Required (`'css'`, `'xpath'`, `'test_id'`, `'role_name'`, `'text'`).
  - `locator_value`: `TEXT`, Required (e.g., `'#login-button'`).
  - `stability_score`: `FLOAT`, Required, Default `1.0` (0.0 to 1.0).
  - `last_verified_at`: `TIMESTAMP`, Optional.
  - `is_active`: `BOOLEAN`, Required, Default `1`.
  - **Constraints**: `UNIQUE(element_id, locator_type, locator_value)`.
- **Table**: `locator_validations` (New)
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `locator_id`: `TEXT`, Required, Foreign Key $\to$ `locator_candidates(id)` ON DELETE CASCADE.
  - `run_id`: `TEXT`, Optional, Foreign Key $\to$ `exploration_runs(id)` ON DELETE SET NULL.
  - `resolved`: `BOOLEAN`, Required, Whether element was found.
  - `match_count`: `INTEGER`, Required, 1 = unique, $>1$ = ambiguous.
  - `resolution_time_ms`: `FLOAT`, Optional.
  - `tested_at`: `TIMESTAMP`, Required, UTC timestamp.

### 7.6 Action Transitions & Attempts (`ActionTransitionRecord` & `TransitionAttemptRecord`)
- **Table**: `action_transitions`
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `website_id`: `TEXT`, Required, Foreign Key $\to$ `websites(id)` ON DELETE CASCADE.
  - `source_state_id`: `TEXT`, Required, Foreign Key $\to$ `page_states(id)` ON DELETE CASCADE.
  - `target_state_id`: `TEXT`, Optional, Foreign Key $\to$ `page_states(id)` ON DELETE SET NULL.
  - `target_element_id`: `TEXT`, Optional, Foreign Key $\to$ `semantic_elements(id)` ON DELETE SET NULL.
  - `action_type`: `TEXT`, Required (`'click'`, `'input'`, `'navigate'`, `'select'`, `'scroll'`).
  - `action_params_json`: `TEXT`, Required, Sanitized input parameters (all secrets redacted).
  - `validation_status`: `TEXT`, Required, Default `'uncertain'` (`'validated'`, `'uncertain'`, `'stale'`, `'failed'`).
  - `success_count`: `INTEGER`, Required, Default `0`.
  - `failure_count`: `INTEGER`, Required, Default `0`.
  - `preconditions_json`: `TEXT`, Required, Grounded preconditions contract.
  - `precondition_status`: `TEXT`, Required, Default `'unverified'` (`'satisfied'`, `'unverified'`, `'failed'`).
  - `expected_outcome`: `TEXT`, Optional.
  - `created_at`: `TIMESTAMP`, Required, UTC timestamp.
  - `last_tested_at`: `TIMESTAMP`, Required, UTC timestamp.
- **Table**: `validation_attempts`
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `transition_id`: `TEXT`, Required, Foreign Key $\to$ `action_transitions(id)` ON DELETE CASCADE.
  - `run_id`: `TEXT`, Optional, Foreign Key $\to$ `exploration_runs(id)` ON DELETE SET NULL.
  - `source_state_id`: `TEXT`, Required, Foreign Key $\to$ `page_states(id)` ON DELETE CASCADE.
  - `target_state_id`: `TEXT`, Optional, Foreign Key $\to$ `page_states(id)` ON DELETE SET NULL.
  - `outcome`: `TEXT`, Required (`ValidationOutcome` enum value).
  - `rule_name`: `TEXT`, Optional, Name of outcome verification rule.
  - `evidence_json`: `TEXT`, Required, Redacted before/after evidence diff.
  - `rationale`: `TEXT`, Optional.
  - `tested_at`: `TIMESTAMP`, Required, UTC timestamp.

### 7.7 Evidence Artifact References (`ArtifactReferenceRecord`)
- **Table**: `artifact_references` (New)
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `run_id`: `TEXT`, Optional, Foreign Key $\to$ `exploration_runs(id)` ON DELETE SET NULL.
  - `state_id`: `TEXT`, Optional, Foreign Key $\to$ `page_states(id)` ON DELETE CASCADE.
  - `artifact_type`: `TEXT`, Required (`'dom_snapshot'`, `'screenshot'`, `'playwright_trace'`, `'har_network'`).
  - `file_path`: `TEXT`, Required, Relative path within workspace `data/` directory.
  - `content_hash`: `TEXT`, Required, SHA256 of file bytes.
  - `file_size_bytes`: `INTEGER`, Required.
  - `captured_at`: `TIMESTAMP`, Required, UTC timestamp.

### 7.8 Typed Graph Relationships (`GraphEdgeRecord`)
- **Table**: `graph_edges` (New, or indexed view over transitions)
  - `id`: `TEXT`, Required, Primary Key (UUID4).
  - `website_id`: `TEXT`, Required, Foreign Key $\to$ `websites(id)` ON DELETE CASCADE.
  - `source_node_type`: `TEXT`, Required (`'state'`, `'element'`, `'run'`).
  - `source_node_id`: `TEXT`, Required.
  - `target_node_type`: `TEXT`, Required (`'state'`, `'element'`, `'artifact'`).
  - `target_node_id`: `TEXT`, Required.
  - `relationship_type`: `TEXT`, Required (`'TRANSITIONS_TO'`, `'CONTAINS_ELEMENT'`, `'TARGETS_CONTROL'`, `'HAS_EVIDENCE'`).
  - `weight`: `FLOAT`, Required, Default `1.0`.
  - `properties_json`: `TEXT`, Optional, Default `'{}'`.

### 7.9 Requirements, Test Cases, Executions & Defects
- **Table**: `test_cases` (New)
  - `id`: `TEXT`, Required, Primary Key (`tc_{uuid}`).
  - `website_id`: `TEXT`, Required, Foreign Key $\to$ `websites(id)` ON DELETE CASCADE.
  - `title`: `TEXT`, Required.
  - `description`: `TEXT`, Optional.
  - `workflow_path_json`: `TEXT`, Required, Ordered array of `transition_id`s.
  - `assertions_json`: `TEXT`, Required, Array of expected post-conditions.
  - `generated_by_agent`: `TEXT`, Required (e.g., `'automation_test_dev_agent'`).
  - `created_at`: `TIMESTAMP`, Required, UTC timestamp.
- **Table**: `defects` (New)
  - `id`: `TEXT`, Required, Primary Key (`bug_{uuid}`).
  - `website_id`: `TEXT`, Required, Foreign Key $\to$ `websites(id)` ON DELETE CASCADE.
  - `run_id`: `TEXT`, Optional, Foreign Key $\to$ `exploration_runs(id)` ON DELETE SET NULL.
  - `state_id`: `TEXT`, Optional, Foreign Key $\to$ `page_states(id)` ON DELETE SET NULL.
  - `transition_id`: `TEXT`, Optional, Foreign Key $\to$ `action_transitions(id)` ON DELETE SET NULL.
  - `defect_type`: `TEXT`, Required (`'console_error'`, `'outcome_contradicted'`, `'unresponsive_control'`, `'accessibility_violation'`).
  - `severity`: `TEXT`, Required (`'critical'`, `'high'`, `'medium'`, `'low'`).
  - `title`: `TEXT`, Required.
  - `details_json`: `TEXT`, Required, Error stacks, console messages, reproduction steps.
  - `evidence_artifact_id`: `TEXT`, Optional, Foreign Key $\to$ `artifact_references(id)`.
  - `detected_at`: `TIMESTAMP`, Required, UTC timestamp.

### 7.10 Provenance & Schema Versioning (`SchemaMigrationRecord`)
- **Table**: `schema_migrations` (Replacing single-row `schema_version`)
  - `version`: `INTEGER`, Required, Primary Key (e.g., 1, 2, 3).
  - `migration_name`: `TEXT`, Required (e.g., `'0002_add_semantic_elements_and_locators'`).
  - `applied_at`: `TIMESTAMP`, Required, UTC timestamp.
  - `checksum`: `TEXT`, Required, SHA256 of migration script content.

---

## 8. Migration and Rollback Risks

| Risk Area | Risk Level | Description | Mitigation Strategy |
| :--- | :---: | :--- | :--- |
| **Table Locking During Migrations** | Low | Long-running `ALTER TABLE` or index creation locking SQLite WAL database. | Execute all DDL in a single short-lived transaction. Set `busy_timeout = 10000` ms. |
| **Data Loss During Table Upgrades** | Low | Destructive `DROP TABLE` or incompatible column alterations. | **Strict Zero-Destructive Migration Policy**: All Stage 2 migrations must be purely additive (`ADD COLUMN`, `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`). Never drop existing columns. |
| **Legacy Page State Discrepancies** | Medium | 5 legacy states have `canonical_id = NULL`. | Run an idempotent, read-verify-update backfill script that reads each legacy snapshot, invokes `CanonicalStateIdentityBuilder.build()`, and writes `canonical_id`. |
| **Existing Dataset Consumers** | Low | Downstream agents expecting schema v2.0 `ObservationDataset`. | Retain all existing fields in `ObservationDataset`. Add new fields (`semantic_elements`, `validation_attempts`, `test_cases`) as optional with defaults (`Field(default_factory=list)`). |
| **Failed Migration Recovery** | Medium | A multi-step migration script fails midway on a user's database. | Wrap migration steps in atomic transactions. Maintain a versioned down-migration script for each revision. |

---

## 9. Tests Executed and Their Actual Results

In accordance with Stage 1 read-only constraints, all tests were executed against isolated temporary databases (`tempfile.TemporaryDirectory`) or via read-only SQLite URI connections (`?mode=ro`). Zero production database writes occurred.

### 9.1 Database Read-Only Inspection Scripts

| Script Name | Target | Purpose | Result / Verdict |
| :--- | :--- | :--- | :--- |
| `scratch/db_audit.py` | `data/knowledge/knowledge.db?mode=ro` | Extracted physical row counts, column types, foreign keys, indexes, and sample rows across all 8 tables. | **SUCCESS**: Confirmed 8 tables, 74 page states, 3,884 elements, 119 transitions, 27 runs, 115 validation attempts, 0 embeddings. |
| `scratch/integrity_check.py` | `data/knowledge/knowledge.db?mode=ro` | Evaluated orphan records, duplicate canonical IDs, running runs, snapshot integrity, and sensitive credential leakage. | **SUCCESS**: Identified 4 running runs, 6 sensitive parameter leaks, 0 orphan elements, 0 missing snapshot files, 4 empty DOM snapshots. |
| `scratch/deep_audit.py` | `data/knowledge/knowledge.db?mode=ro` | Tested target element linking, status/count mismatches, legacy null canonical states, selector structure, and cross-website edges. | **SUCCESS**: Confirmed 119/119 transitions have `target_element_id = NULL`, 1 status/count mismatch, 5 legacy null canonical states, 2 cross-website transitions. |

### 9.2 Regression & Release Verification Suites

| Test Suite / Command | Execution Command | Tests | Status | Observed Results & Notes |
| :--- | :--- | :---: | :---: | :--- |
| **Tier 1: Static Integrity** | `ruff check --select F821 exploration/ knowledge/` | 14 files | **PASS** | 0 undefined variable names or syntax errors. |
| **Knowledge Store Unit Suite** | `pytest -o pythonpath=.. exploration/tests/test_phase1_baseline.py knowledge/tests/test_knowledge_store.py -v` | 15 | **PASS** | 15 passed in 2.56s. Verified website deduplication, page state hashing, element persistence, and sensitive data exclusion on isolated temporary databases. |
| **Production Readiness Suite** | `pytest -o pythonpath=.. exploration/tests/test_phase8_production_readiness.py -v` | 16 | **PASS** | 16 passed in 11.24s. Verified network isolation, replay rejection on ambiguous/disabled targets, persistence failure handling, and concurrent SQLite access integrity. |
| **Direct Knowledge Tests** | `pytest -o pythonpath=.. knowledge/tests/test_action_graph.py -v` | 14 | **FAIL** (Collection) | Module collection failed due to circular import between `knowledge.store` and `exploration.state_identity`. Confirmed Finding [P2-3]. |

---

## 10. Precise Stage 2 Implementation Plan

Stage 2 will implement the reusable website intelligence store. Implementation will strictly adhere to the proposed contracts and follow an ordered, verifiable migration path.

### Phase 2.1: Schema Versioning & Additive Database Migration
1. **Create `schema_migrations` Table**: Migrate from single-row `schema_version` to an auditable migrations log.
2. **Execute Additive Migration `0002_stage2_intelligence_store.sql`**:
   - Add `website_id` FK to `action_transitions`.
   - Create `route_templates` table.
   - Create `semantic_elements` table.
   - Create `locator_candidates` and `locator_validations` tables.
   - Create `artifact_references` table.
   - Create `test_cases`, `test_executions`, and `defects` tables.
   - Create `graph_edges` table.
3. **Write Idempotent Backfill Script**:
   - Backfill `canonical_id` on the 5 legacy `page_states`.
   - Populate `semantic_elements` and `locator_candidates` from existing `elements` table.
   - Redact plaintext secrets from historical `action_transitions.action_params_json`.
   - Populate `website_id` on historical `action_transitions` from `source_state_id`.

### Phase 2.2: Bug Fixes for Critical Audit Defects (P0 & P1)
1. **Fix Target Element Resolution in Adapter & Runner**:
   - Update `exploration/adapter.py:exploration_step_end` to resolve element index (`index: 93`) against the live `selector_map`.
   - Pass resolved element metadata and semantic element ID into `runner.record_step_transition()`.
   - Eliminate the 100% missing `target_element_id` defect.
2. **Harden Credential Redaction**:
   - Update `sanitize_dict_data()` in `knowledge/snapshot.py` to inspect dictionary values as well as keys.
   - Automatically redact string values matching credentials or dispatched to input fields with `type="password"`.
3. **Fix Canonical Identity in ObservationDataset Export**:
   - Update `knowledge/store.py:export_observation_dataset()` to map `canonical_id`, `canonical_fingerprint`, and `ui_context_json` to `PageState`.
   - Add `validation_attempts` to `ObservationDataset` contract.
4. **Resolve Circular Import**:
   - Decouple `knowledge.store` from `exploration.state_identity` using dependency injection or moving canonical builders to a shared core module.

### Phase 2.3: Agent Interface Views & Intelligence Query Service
1. **Implement Specialized Downstream Agent Views**:
   - **Automation Test-Dev Agent View**: Queries stable workflow paths with top-ranked locators and assertion checkpoints.
   - **Manual Testing Agent View**: Queries page state sitemaps, unvisited interactive frontiers, and reproduction steps.
   - **Analyzer Agent View**: Queries form schemas, accessibility violations, console errors, and performance metrics.
2. **Add Unit & Integration Verification Suite**:
   - Verify all Stage 2 migrations run cleanly on fresh and existing databases.
   - Verify zero regression across existing 175 release check tests.

---

> [!IMPORTANT]
> **Stage 1 Complete**: This audit report is grounded in physical code and database evidence. All findings are classified and documented. In accordance with user instructions, no production code has been modified and no migrations have been executed. We await review and approval before proceeding with Stage 2.

