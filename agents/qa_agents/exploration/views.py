from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class SiteProfile(BaseModel):
    """What exploration may use and do on one site. Secrets stay in environment variables."""
    environment: str = 'test'
    # Field keyword (matched against label, name, id, placeholder) -> value to type
    field_values: dict[str, str] = Field(default_factory=dict)
    # Field keyword -> name of the environment variable holding the value
    credentials: dict[str, str] = Field(default_factory=dict)
    # Regexes of control labels that are safe here though they look consequential, e.g. "checkout"
    allowed_action_patterns: list[str] = Field(default_factory=list)

    @classmethod
    def from_file(cls, path: str | Path) -> SiteProfile:
        return cls.model_validate(json.loads(Path(path).read_text(encoding='utf-8')))

    def value_for(self, field_description: str) -> str | None:
        """The configured value for a field, or None if the profile has none."""
        text = field_description.lower()
        for keyword, env_name in self.credentials.items():
            if keyword.lower() in text and os.environ.get(env_name):
                return os.environ[env_name]
        for keyword, value in self.field_values.items():
            if keyword.lower() in text:
                return value
        return None


# ============================================================================
# Phase 1 Target Contracts (Baseline Interface Definitions)
# ============================================================================


class CandidateAction(BaseModel):
    """Normalized candidate interaction identified on a page state."""
    candidate_id: str = Field(default_factory=lambda: str(uuid4()))
    action_type: str = 'click'  # 'click', 'input', 'navigate', etc.
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element_id: str | None = None
    target_element_selector: str | None = None
    target_element_index: int | None = None
    element_fingerprint: str | None = None  # stable across renders, unlike target_element_index
    label: str | None = None  # visible text or ax_name
    source_state_id: str
    source_canonical_id: str | None = None
    target_metadata: dict[str, Any] = Field(default_factory=dict)
    origin: str = 'deterministic_extraction'  # 'deterministic_extraction', 'llm_suggestion'
    status: str = 'pending'  # 'pending', 'selected', 'executed', 'failed', 'skipped', 'completed'
    priority_score: float = 0.0
    score_reasons: list[str] = Field(default_factory=list)
    prerequisites: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(arbitrary_types_allowed=True)


