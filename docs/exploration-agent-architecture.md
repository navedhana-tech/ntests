# Exploration Agent — Architecture Assessment, Baseline & Phase 1 Specifications

## 1. Executive Summary

This document establishes the architecture baseline, execution trace, module responsibilities, contract definitions, and audit findings for the Persistent Exploration Agent subsystem within `browser_use`.

Based on our architectural decisions, the Exploration Agent is designed around four core principles:
1. **Planning**: Hybrid — deterministic prioritizer (unvisited frontier, landmark coverage, deduplication) combined with LLM reasoning for ambiguous UI decisions.
2. **Action Execution**: Exactly one browser action per observe–validate cycle (`max_actions_per_step=1`).
3. **Persistence**: Incremental — transactionally persist action attempts, resulting observations, and validation evidence immediately following each step.
4. **Website Scope**: Strict hostname allowlist with explicit authorization for subdomains, scheme validation, and redirection guards (replacing substring matching).

---

## 2. Current Architecture & Execution Flow

### 2.1 Component Overview

| Component | File Path | Current Role in Codebase |
| :--- | :--- | :--- |
| **CLI / Entry Point** | [`run_exploration.py`](file:///e:/Research_Proects/browser-kernal/browser_use/run_exploration.py) | CLI argument parser, browser session setup, local LLM wiring, run invocation, and dataset export. |
| **Adapter / Orchestrator** | [`exploration/adapter.py`](file:///e:/Research_Proects/browser-kernal/browser_use/exploration/adapter.py) | `PersistentExplorationAgent` & `ExplorationAgentAdapter`. Manages replay checks, agent construction, step hooks, safety guards, and run summary. |
| **Runner** | [`exploration/runner.py`](file:///e:/Research_Proects/browser-kernal/browser_use/exploration/runner.py) | `ExplorationRunner`. Manages active run IDs, state discovery counters, step transition ingestion, and summary generation. |
| **State Engine** | [`exploration/state_engine.py`](file:///e:/Research_Proects/browser-kernal/browser_use/exploration/state_engine.py) | `StateEngine`. Hashes DOM landmarks and page structure, extracts interactive elements, creates/retrieves `PageState` records. |
| **Replay Service** | [`exploration/replay.py`](file:///e:/Research_Proects/browser-kernal/browser_use/exploration/replay.py) | `WorkflowReplayService`. Replays known paths using element locators, detects stale transitions on failure. |
| **Knowledge Store** | [`knowledge/store.py`](file:///e:/Research_Proects/browser-kernal/browser_use/knowledge/store.py) | `WebsiteKnowledgeStore`. SQLite repository for websites, page states, elements, action transitions, exploration runs, and exports. |
| **Snapshot Storage** | [`knowledge/snapshot.py`](file:///e:/Research_Proects/browser-kernal/browser_use/knowledge/snapshot.py) | `SnapshotStorage`. Serializes detailed page DOM, accessibility tree, and screenshots to disk with sensitive data masking. |
| **Retriever** | [`knowledge/retriever.py`](file:///e:/Research_Proects/browser-kernal/browser_use/knowledge/retriever.py) | `HybridRAGRetriever`. Combines vector semantic search over state targets with NetworkX graph search over transitions. |
| **Data Contracts** | [`knowledge/views.py`](file:///e:/Research_Proects/browser-kernal/browser_use/knowledge/views.py) | Models: `WebsiteIdentity`, `PageState`, `ElementDescriptor`, `ActionTransition`, `ExplorationRun`, `ObservationDataset`. |
| **Database Schema** | [`knowledge/db.py`](file:///e:/Research_Proects/browser-kernal/browser_use/knowledge/db.py) | SQLite connection manager with WAL mode, foreign keys, and schema definition (`SCHEMA_V1`). |
| **Browser Agent** | [`agent/service.py`](file:///e:/Research_Proects/browser-kernal/browser_use/agent/service.py) | Underlying LLM agent executing browser actions, calling LLM, managing conversation history. |
| **Prompts** | [`agent/prompts.py`](file:///e:/Research_Proects/browser-kernal/browser_use/agent/prompts.py) | `SystemPrompt`. Manages base system prompt loading and supports `override_system_message` and `extend_system_message`. |

---

### 2.2 Trace of Current Execution Flow

```
[1. CLI Entry Point: run_exploration.py]
  │
  ├── 1.1 Parse CLI args (url, max_steps, max_states, headless, replay, vector, export)
  ├── 1.2 Initialize ChatOpenAI (local Qwen3.5 LLM at http://127.0.0.1:8080/v1)
  ├── 1.3 Configure BrowserProfile & BrowserSession
  ├── 1.4 Initialize ExplorationConfig & WebsiteKnowledgeStore
  └── 1.5 Instantiate PersistentExplorationAgent
        │
[2. PersistentExplorationAgent.run(max_steps)]
  │
  ├── 2.1 browser_session.start()
  ├── 2.2 Initial navigation (if current_url is blank/about:blank and URL is in task string)
  ├── 2.3 Observe initial state:
  │     ├── browser_session.get_browser_state_summary(include_screenshot=False)
  │     ├── state_engine.observe(raw_state) -> (site, current_page_state)
  │     └── runner.start_run(site.origin, task) -> run_id
  ├── 2.4 Auto-populate allowed_domains = [site.domain] if not explicitly set
  │
  ├── 2.5 Knowledge Retrieval:
  │     └── retriever.retrieve(task, current_state) -> candidate workflow paths
  │
  ├── 2.6 Workflow Replay (if enable_replay=True and candidate.score >= 25.0):
  │     ├── replay_service.replay_workflow(...)
  │     ├── If Replay SUCCEEDS:
  │     │     ├── runner.finish_run(status='completed')
  │     │     └── Return synthetic empty AgentHistoryList
  │     └── If Replay FAILS:
  │           └── Log warning, mark stale transitions, fall through to Step 2.7
  │
  ├── 2.7 Fallback to Agent LLM Exploration:
  │     ├── Calculate remaining_steps = max(1, max_steps - reused_transitions_count)
  │     ├── _build_agent() -> Agent(task, llm, browser_session, **combined_kwargs)
  │     └── agent.run(max_steps=remaining_steps, on_step_start=..., on_step_end=...)
  │           │
  │           ├── [Hook: on_step_start(ag)]
  │           │     ├── Capture step_source_state
  │           │     ├── Boundary Check 1: Anti-bot / CAPTCHA challenge detection
  │           │     ├── Boundary Check 2: Max unique states limit check
  │           │     └── Boundary Check 3: Domain scope restriction (go_back if off-domain)
  │           │
  │           ├── [Agent Step Execution]
  │           │     ├── LLM generates action(s)
  │           │     └── Controller executes action(s) on browser
  │           │
  │           └── [Hook: on_step_end(ag)]
  │                 ├── Capture target_state
  │                 ├── Iterate through model_output.action list:
  │                 │     ├── Check consequential action guard (keyword matching on action_str)
  │                 │     ├── Determine is_success from ActionResult.error is None
  │                 │     ├── Attribute after_state (intermediate vs terminal in step)
  │                 │     ├── Sanitize sensitive fields in action_params
  │                 │     └── runner.record_step_transition(...)
  │                 │           └── store.record_action_transition(...)
  │                 └── Update instrumentation metrics
  │
  └── 2.8 Finish run:
        └── runner.finish_run(status='completed' | 'failed') -> ExplorationSummary

[3. Post-Run Dataset Export]
  │
  ├── 3.1 agent.export_dataset(file_path)
  │     └── store.export_observation_dataset_json(file_path)
  │           └── store.export_observation_dataset()  <-- Implicit website scoping bug!
  └── 3.2 Offline verification: ObservationDataset.load_from_json(export_file)
```

---

## 3. Detailed Audit of Architectural Gaps

### 3.1 Prompt Integration & LLM Role (Gap 1)
- **Current Code**: In `PersistentExplorationAgent._build_agent()`, `Agent` is instantiated with the general browser-agent system prompt from `browser_use/agent/system_prompts/system_prompt_browser_use.md`.
- **Existing Capability**: `Agent.__init__` in `agent/service.py` natively exposes `override_system_message: str | None = None` and `extend_system_message: str | None = None`. `SystemPrompt` in `agent/prompts.py` (lines 48–57) respects `override_system_message` completely when provided.
- **Identified Defect**: Exploration currently uses task-completion instructions (aimed at finishing a user task and calling `done()`) rather than exploratory instructions (discovering unvisited paths, identifying interactable controls, detecting errors, and systematically mapping the state graph).
- **Target Solution (Phase 2)**: Create a dedicated exploration prompt template (`exploration/prompts/system_prompt_exploration.md`) and pass it via `override_system_message` in `_build_agent()` while preserving caller overrides.

### 3.2 Multi-Action vs Single-Action Invariant (Action Execution Principle)
- **Current Code**: `Agent` defaults to `max_actions_per_step = 5`. When the model returns multiple actions in a single step, `exploration_step_end` attempts to attribute intermediate actions to `step_source_state` and only the final action to `target_state`.
- **Identified Defect**: Multi-action steps make intermediate observations unobservable. If Action 1 clicks a menu and Action 2 clicks an item in the opened menu, the menu-open state is never captured in SQLite or snapshot storage.
- **Target Solution**: Force `max_actions_per_step = 1` for exploration runs. Each cycle strictly follows: Observe State $S_t \to$ Propose 1 Action $A_t \to$ Execute $A_t \to$ Observe State $S_{t+1} \to$ Validate Outcome.

### 3.3 Action Execution vs Outcome Validation (Gap 3)
- **Current Code**: `store.record_action_transition()` sets `validation_status = 'validated'` whenever `is_success = True`. In `exploration/adapter.py`, `is_success` is computed solely as:
  ```python
  is_success = bool(act_result and act_result.error is None)
  ```
- **Identified Defect**: Tool execution success merely proves the Playwright click or input call did not throw an exception. It does *not* prove that the intended application outcome (e.g. form submitted, modal opened, user logged in, product added to cart) actually occurred.
- **Target Solution**: Disentangle execution status from outcome validation. Introduce `ValidationResult` and an explicit `OutcomeValidator` in Phase 5. In Phase 1, document that `ActionTransition.validation_status` indicates operational execution success and must be corroborated by observable post-conditions.

### 3.4 Missing Provenance & Transition Evidence (Gap 4)
- **Current Code**:
  - `store.record_action_transition()` supports `target_element_id`, `preconditions`, and `expected_outcome`.
  - However, `ExplorationRunner.record_step_transition()` does not collect or pass `target_element_id`, `preconditions`, or `expected_outcome`.
  - In `knowledge/db.py`, the `validation_attempts` table (`id`, `transition_id`, `run_id`, `tested_at`, `success`, `observed_state_id`, `error_message`) is defined in `SCHEMA_V1` but is never written to by `store.py`.
  - `action_transitions` does not carry a `run_id`, so transitions cannot be traced to the specific exploration run that created them without a join through `validation_attempts`.
- **Target Solution**: Pass element IDs and expected outcomes through `runner.record_step_transition()`. Record each execution into `validation_attempts` to establish full run provenance without modifying the table schema of `action_transitions`.

### 3.5 Implicit Website Scoping in Export (Gap 5)
- **Current Code**:
  ```python
  # exploration/adapter.py:396-397
  if file_path:
      self.knowledge_store.export_observation_dataset_json(file_path=file_path)
  return self.knowledge_store.export_observation_dataset()
  ```
  Neither call passes `website_id_or_domain`.
  In `knowledge/store.py`:572-574:
  ```python
  else:
      cur = conn.execute("SELECT * FROM websites ORDER BY updated_at DESC LIMIT 1;")
  ```
- **Identified Defect**: If multiple websites exist in the SQLite database (e.g., after testing or multi-site runs), `export_dataset()` exports whichever website was updated most recently, leading to non-deterministic dataset exports.
- **Target Solution**: Pass `self.runner._current_website.id` explicitly to `export_observation_dataset(website_id_or_domain=...)` so the exported dataset is strictly scoped to the active run.

### 3.6 Safety & Domain Boundary Policy (Gap 6)
- **Current Code**:
  ```python
  # exploration/adapter.py:270
  if domain and not any(allowed.lower() in domain for allowed in self.config.allowed_domains):
  ```
  and
  ```python
  # exploration/adapter.py:316-318
  act_str = f"{action_type} {json.dumps(action_params)}".lower()
  if any(dis in act_str for dis in self.config.disallowed_actions):
  ```
- **Identified Defect**: Substring matching (`"example.com" in "evil-example.com"`) is insecure and can allow unauthorized external navigation. Consequential action detection matches arbitrary substrings within serialized JSON.
- **Target Solution**: Implement exact hostname validation using `urllib.parse.urlsplit(url).hostname`. Explicitly support allowed subdomains via exact suffix checking (`.domain.com`) or explicit configuration. Check consequential actions against typed action models rather than raw strings.

---

## 4. Proposed Target Contracts (Phase 1 Baseline)

To decouple exploration logic without disrupting existing code, we define five target contracts in `browser_use/exploration/views.py`:

### 4.1 ExplorationRunContext
Contextual state bundle for the active exploration session.
```python
class ExplorationRunContext(BaseModel):
    run_id: str
    website_id: str
    target_domain: str
    allowed_hostnames: list[str] = Field(default_factory=list)
    environment: str = 'production'
    max_steps: int = 30
    max_states: int = 50
    steps_taken: int = 0
    discovered_states_count: int = 0
    current_state_id: str | None = None
    status: str = 'running'
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
```

### 4.2 ExplorationDecision
Structured action recommendation output by the hybrid planner.
```python
class ExplorationDecision(BaseModel):
    decision_id: str = Field(default_factory=lambda: str(uuid4()))
    source_state_id: str
    action_type: str  # e.g., 'click', 'input', 'navigate'
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element_id: str | None = None
    target_element_selector: str | None = None
    rationale: str
    priority: str = 'medium'  # 'high', 'medium', 'low'
    risk_level: str = 'safe'  # 'safe', 'consequential', 'forbidden'
    expected_observable_effect: str | None = None
    should_stop: bool = False
    stop_reason: str | None = None
```

### 4.3 ActionAttempt
Detailed record of a single action attempt, linking the planner decision to browser observation.
```python
class ActionAttempt(BaseModel):
    attempt_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str
    source_state_id: str
    decision: ExplorationDecision
    executed: bool = False
    blocked_by_safety: bool = False
    execution_error: str | None = None
    target_state_id: str | None = None
    resulting_observation_hash: str | None = None
    duration_ms: float = 0.0
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
```

### 4.4 ValidationResult
Validation outcome evaluating whether the application reached the intended observable state.
```python
class ValidationOutcome(str, Enum):
    PASSED = 'passed'
    FAILED = 'failed'
    NOT_VERIFIED = 'not_verified'
    BLOCKED = 'blocked'
    SKIPPED = 'skipped'

class ValidationResult(BaseModel):
    attempt_id: str
    expected_effect: str | None = None
    observed_effect: str | None = None
    outcome: ValidationOutcome = ValidationOutcome.NOT_VERIFIED
    assertion_details: dict[str, Any] = Field(default_factory=dict)
    evidence_snapshot_id: str | None = None
    validated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
```

### 4.5 ExplorationReport
Comprehensive summary report generated upon run completion.
```python
class ExplorationReport(BaseModel):
    run_id: str
    website_id: str
    task: str
    status: str
    total_steps: int
    discovered_states_count: int
    reused_transitions_count: int
    failed_actions_count: int
    blocked_actions_count: int = 0
    verified_transitions_count: int = 0
    coverage_summary: dict[str, Any] = Field(default_factory=dict)
    stopping_reason: str = 'budget_exhausted'
```

---

## 5. Incremental Persistence & Recovery Architecture

```
┌──────────────────────────────────────────────────────────┐
│                   Step Execution Cycle                   │
└──────────────────────────────────────────────────────────┘
                            │
               1. Generate ExplorationDecision
                            │
                            ▼
               2. ActionSafetyGate.evaluate()
                            │
              ┌─────────────┴─────────────┐
              ▼                           ▼
          [Blocked]                   [Allowed]
              │                           │
  Record Attempt (Blocked)       Execute Action on Browser
  Commit to SQLite & Snapshot             │
              │                           ▼
              │                  Observe Post-Action State
              │                           │
              │                           ▼
              │                  Validate Observable Effect
              │                           │
              │                           ▼
              │                  runner.record_step_transition()
              │                  Record validation_attempt (with run_id)
              │                           │
              └─────────────┬─────────────┘
                            │
                            ▼
      Transactionally Commit to SQLite (WAL mode)
      Persist snapshot JSON to disk immediately
```

### Key Guarantees:
1. **Crash Resilience**: Because SQLite operates in `WAL` mode (`PRAGMA synchronous = NORMAL`), transitions and states are committed on every step. A process termination at step $N$ retains steps $1 \dots N-1$ intact.
2. **Snapshot Decoupling**: Large DOM structures and screenshots are stored on the filesystem (`data/knowledge/snapshots/`) with cryptographic content hashes stored in SQLite `page_states.content_hash`.
3. **Data Masking**: Before writing snapshots or action parameters, all sensitive fields (`password`, `token`, `secret`, `api_key`, `credit_card`) are sanitized using `sanitize_dict_data()`.

---

## 6. Implementation Backlog for Subsequent Phases

| Phase | Title | Core Deliverables | Modifying Files |
| :---: | :--- | :--- | :--- |
| **Phase 2** | **Dedicated Exploration Prompt & Configuration** | - Create `exploration/prompts/system_prompt_exploration.md`<br>- Create prompt loader utility<br>- Wire into `_build_agent()` via `override_system_message`<br>- Enforce `max_actions_per_step = 1`<br>- Maintain caller override precedence | `exploration/adapter.py`<br>`exploration/prompts/`<br>`exploration/tests/` |
| **Phase 3** | **Hybrid Exploration Planner & Candidate Queue** | - Implement `ExplorationPlanner` (unvisited element frontier + LLM ranking)<br>- Implement `CandidateActionQueue`<br>- Avoid redundant actions from same state<br>- Systematic stopping conditions | `exploration/planner.py`<br>`exploration/queue.py`<br>`exploration/tests/` |
| **Phase 4** | **Deterministic Safety Gate & Scope Enforcement** | - Exact hostname allowlist matching<br>- Subdomain authorization policy<br>- External link interception & go-back<br>- Typed consequential action blocker | `exploration/safety.py`<br>`exploration/adapter.py`<br>`exploration/tests/` |
| **Phase 5** | **Outcome Validation & Run Provenance** | - Implement `OutcomeValidator`<br>- Record run provenance via `validation_attempts`<br>- Grounded element ID tracking in transitions<br>- Distinguish tool success from outcome verification | `exploration/validator.py`<br>`exploration/runner.py`<br>`knowledge/store.py`<br>`knowledge/tests/` |
| **Phase 6** | **State Identity Refinement & Replay Preconditions** | - Modal / overlay / error state differentiation<br>- Precondition checking before workflow replay<br>- Dynamic locator resolution & staleness detection | `exploration/state_engine.py`<br>`exploration/replay.py`<br>`exploration/tests/` |
| **Phase 7** | **Run-Scoped Dataset Export & Integrity Verification** | - Explicit `website_id` scoping in `export_dataset()`<br>- Export cross-referencing validator<br>- Verify snapshot, element, and transition completeness | `exploration/adapter.py`<br>`knowledge/store.py`<br>`knowledge/tests/` |
| **Phase 8** | **End-to-End Live Validation & Regression** | - Full workflow test on local test server<br>- Benchmark discovery, replay, mutation recovery<br>- Comprehensive coverage report | `exploration/tests/`<br>`testliveExploration.py` |
