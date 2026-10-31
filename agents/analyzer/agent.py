"""Audits website health from stored evidence."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from browser_use.knowledge.consumers import (
    StructuredWebsiteAudit,
    WebsiteAnalyzerConsumer,
)

logger = logging.getLogger(__name__)


class WebsiteAnalysisResult(BaseModel):
    """Audit analysis result strictly enforcing 4-tier separation and scope disclaimers."""
    website_id: str
    domain: str
    audit: StructuredWebsiteAudit
    fact_count: int
    heuristic_count: int
    recommendation_count: int
    evidence_scope_summary: str
    certification_disclaimers: list[str] = Field(
        default_factory=lambda: [
            "This report reflects strictly measured facts from stored exploration sessions.",
            "It does NOT constitute comprehensive security penetration testing.",
            "It does NOT constitute formal WCAG 2.1/2.2 AA accessibility certification.",
            "It does NOT constitute exhaustive performance load benchmarking.",
        ]
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


class WebsiteAnalyzerAgent:
    """
    Downstream agent entry point for website reliability and health audits.

    Responsibilities:
    - Retrieves structured reliability report from stored DOM evidence.
    - Partitions findings strictly into:
      1. Directly measured facts
      2. Derived statistics
      3. Heuristic findings
      4. Recommendations requiring manual confirmation
    - Explicitly bounds evidence scope and disclaims uncertified compliance claims.
    - Strictly read-only: does not execute browser actions.
    """

    def __init__(
        self,
        website_id: str,
        store: Any | None = None,
        consumer: WebsiteAnalyzerConsumer | None = None,
    ) -> None:
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        self.website_id = website_id.strip()
        if consumer is not None:
            self.consumer = consumer
        elif store is not None:
            self.consumer = store.get_analyzer_consumer()
        else:
            raise ValueError("Either 'store' or 'consumer' must be provided.")

    def audit_website(self) -> WebsiteAnalysisResult:
        """Produces a 4-tier structured website audit."""
        audit: StructuredWebsiteAudit = self.consumer.get_structured_audit(website_id=self.website_id)

        fact_count = len(audit.measured_facts)
        heuristic_count = len(audit.heuristic_findings)
        rec_count = len(audit.recommendations)

        scope_summary = (
            f"Audit based on {fact_count} measured DOM fact(s) recorded across stored exploration states "
            f"for domain '{audit.domain}'. Produced {heuristic_count} heuristic observation(s) and {rec_count} "
            "recommendation(s) strictly requiring human confirmation."
        )

        return WebsiteAnalysisResult(
            website_id=self.website_id,
            domain=audit.domain,
            audit=audit,
            fact_count=fact_count,
            heuristic_count=heuristic_count,
            recommendation_count=rec_count,
            evidence_scope_summary=scope_summary,
        )
