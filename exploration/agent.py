"""
Persistent Exploration Agent: Unified First-Class Interface.

Seamlessly integrates all nine development phases:
- Phase 1: Core Exploration Contracts (Runner, Knowledge Store, ActionGraph, Ingestion)
- Phase 2: Dedicated Exploration Prompt & 1-Action Execution Invariant (max_actions_per_step=1)
- Phase 3: Hybrid Exploration Planner (Deterministic candidate prioritization + LLM reasoning fallback)
- Phase 4: Safety Gate (Exact hostname matching, consequential action blocking, deferral)
- Phase 4.1: Pre-Commit Navigation Enforcer (CDP Fetch interception of document navigations & redirects)
- Phase 5: Outcome Validation (Browser execution success vs grounded application outcome verification)
- Phase 6: Canonical State Identity & Grounded Replay Preconditions (Dialogs, menus, tabs context)
- Phase 7: Live-Browser Validation & Reliability Hardening (Multi-tab, popups, graceful cleanup)
- Phase 8: Production-Readiness Controls (3-tier network request policy, SQLite boundary, secret redaction)
- Phase 9: Controlled Pilot Observability & Reliability Metrics (Deduplication, latency, provenance)
"""
from __future__ import annotations

from browser_use.exploration.adapter import (
    ExplorationAgentAdapter,
    ExplorationInstrumentation,
    PersistentExplorationAgent,
)

__all__ = [
    "PersistentExplorationAgent",
    "ExplorationAgentAdapter",
    "ExplorationInstrumentation",
]
