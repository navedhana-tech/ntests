# Website Knowledge System & Hybrid Vector/Graph RAG

This subsystem enables persistent website exploration, semantic state discovery, and deterministic workflow reuse across application restarts without relying on hosted external APIs.

---

## Architecture Overview

```
                      +---------------------------------------+
                      |       ExplorationRunner / Agent       |
                      +---------------------------------------+
                                          |
                                          v
                      +---------------------------------------+
                      |              StateEngine              |
                      +---------------------------------------+
                                          |
                                          v
                      +---------------------------------------+
                      |         WebsiteKnowledgeStore         |
                      +---------------------------------------+
                       /                  |                  \
                      v                   v                   v
           +---------------------+ +--------------+ +--------------------+
           |  SQLite (WAL Mode)  | | Snapshots    | | Hybrid RAG         |
           |  - Websites         | | - Sanitized  | | - Exact Match      |
           |  - PageStates       | | - Strips     | | - Lexical Match    |
           |  - Elements         | |   Secrets    | | - VectorIndex      |
           |  - Transitions      | | - Content    | | - ActionGraph BFS  |
           |  - Runs             | |   Hashing    | | - Staleness Checks |
           +---------------------+ +--------------+ +--------------------+
```

---

## Key Modules

| Module | Location | Purpose |
| :--- | :--- | :--- |
| **`views.py`** | [`browser_use/knowledge/views.py`](views.py) | Data models: `WebsiteIdentity`, `PageState`, `ElementDescriptor`, `ActionTransition`, `SnapshotData`, `ValidationStatus`. |
| **`db.py`** | [`browser_use/knowledge/db.py`](db.py) | Connection manager with WAL mode, foreign keys, and versioned schema migrations. |
| **`snapshot.py`** | [`browser_use/knowledge/snapshot.py`](snapshot.py) | Sanitized JSON snapshots with structural fingerprinting and SHA-256 content hashing. |
| **`store.py`** | [`browser_use/knowledge/store.py`](store.py) | `WebsiteKnowledgeStore` persistence facade for states, transitions, elements, and runs. |
| **`graph.py`** | [`browser_use/knowledge/graph.py`](graph.py) | `ActionGraph` for BFS pathfinding, cycle detection, path scoring, and staleness handling. |
| **`vector.py`** | [`browser_use/knowledge/vector.py`](vector.py) | Local CPU/GPU `sentence-transformers` embeddings with SQLite content-hash caching. |
| **`retriever.py`** | [`browser_use/knowledge/retriever.py`](retriever.py) | `HybridRAGRetriever` unifying exact URL, lexical, vector, and graph traversal. |
| **`state_engine.py`** | [`browser_use/exploration/state_engine.py`](../exploration/state_engine.py) | Extracts interactive DOM elements, landmarks, and detects state drift. |
| **`runner.py`** | [`browser_use/exploration/runner.py`](../exploration/runner.py) | Coordinates exploration runs, tracking pre/post states and action outcomes. |
| **`replay.py`** | [`browser_use/exploration/replay.py`](../exploration/replay.py) | Replays previously discovered paths with locator fallbacks and safety guards. |

---

## Quickstart

```python
from browser_use.knowledge import WebsiteKnowledgeStore
from browser_use.exploration import ExplorationRunner, WorkflowReplayService, StateEngine

# 1. Initialize persistent knowledge store (stores in ~/.browser_use/knowledge or custom path)
store = WebsiteKnowledgeStore(storage_dir="./knowledge_data")

# 2. Query Hybrid RAG Retriever for known workflows
results = store.retriever.retrieve(
    current_state_id=current_state.id,
    task_query="apply student bus pass",
    website_id=website.id,
    goal_url="https://portal.gov/bus-pass",
)

if results and results[0].workflow_path:
    print(f"Found validated workflow ({len(results[0].workflow_path)} steps, score={results[0].ranking_score})")
    # Replay safely with locator fallback & safety guards
    replay_service = WorkflowReplayService(store, StateEngine(store))
```

---

## Safety & Consequential Actions Guard

- All authentication headers, passwords, cookies, and sensitive inputs are redacted (`[REDACTED]`) before snapshot persistence.
- Consequential actions (`submit`, `purchase`, `delete`, `pay`) are stopped by `WorkflowReplayService` unless explicit authorization is granted.
- Stale or mutated states are detected by comparing live DOM controls against historical fingerprints, safely halting execution rather than blindly repeating broken actions.

---

## Action-Observation Lifecycle & Separation of Concerns

1. **Lifecycle Guarantee**: Pre-action browser state summary $S_{source}$ is captured at `on_step_start`. Browser Use actions execute through the standard engine. Actual `ActionResult` instances (including errors) and the resulting state $S_{target}$ are captured at `on_step_end`, ensuring transitions reflect reality rather than model intention.
2. **Neutral Observation**: Exploration captures factual, neutral data (states, actions, error messages, HTTP/console statuses) without declaring subjective bug diagnoses or severities.
3. **Offline Observation Dataset Export**: Downstream analysis agents (functional, visual, accessibility, security) consume the standardized `ObservationDataset` offline without initializing a browser session:

```python
from browser_use.knowledge import WebsiteKnowledgeStore, ObservationDataset

# Export from store
store = WebsiteKnowledgeStore(storage_dir="./knowledge_data")
json_export = store.export_observation_dataset_json(website_id_or_domain="example.com")

# Downstream agent loads dataset offline without browser or database dependencies
dataset = ObservationDataset.load_from_json(json_export)
for page in dataset.page_states:
    print(f"Observed Route: {page.url_route}, Elements: {len(dataset.elements)}")
```

