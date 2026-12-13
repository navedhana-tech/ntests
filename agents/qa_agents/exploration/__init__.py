"""The safety gate, importable without browser-use. precommit.py and state_engine.py serve only the browser-use driver
(drivers/web.py) and are imported from their own modules, so they go with it (docs/PLAYWRIGHT-MIGRATION.md, phase 5)."""

from __future__ import annotations

from qa_agents.exploration.safety import (
    DomainPolicyConfig,
    ExplorationSafetyGate,
    SafetyDecision,
    SafetyDecisionStatus,
    normalize_hostname,
)

__all__ = [
    'DomainPolicyConfig',
    'ExplorationSafetyGate',
    'SafetyDecision',
    'SafetyDecisionStatus',
    'normalize_hostname',
]
