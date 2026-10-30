from __future__ import annotations

from browser_use.knowledge.consumers import (
    AutomationTestConsumer,
    AutomationWorkflowSummary,
    ManualTestIdea,
    ManualTestingConsumer,
    ManualTestingGuidance,
    StructuredWebsiteAudit,
    WebsiteAnalyzerConsumer,
)
from browser_use.knowledge.db import DatabaseManager
from browser_use.knowledge.graph import ActionGraph
from browser_use.knowledge.retriever import HybridRAGRetriever, HybridRetrievalResult
from browser_use.knowledge.snapshot import SnapshotStorage
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.vector import LocalEmbeddingEngine, VectorIndex
from browser_use.knowledge.views import (
    ActionTransition,
    ElementDescriptor,
    ExplorationRun,
    ObservationDataset,
    PageState,
    SnapshotData,
    ValidationStatus,
    WebsiteIdentity,
)

__all__ = [
    'DatabaseManager',
    'SnapshotStorage',
    'WebsiteKnowledgeStore',
    'ActionGraph',
    'VectorIndex',
    'LocalEmbeddingEngine',
    'HybridRAGRetriever',
    'HybridRetrievalResult',
    'WebsiteIdentity',
    'PageState',
    'ElementDescriptor',
    'ActionTransition',
    'SnapshotData',
    'ExplorationRun',
    'ObservationDataset',
    'ValidationStatus',
    'AutomationTestConsumer',
    'ManualTestingConsumer',
    'WebsiteAnalyzerConsumer',
    'AutomationWorkflowSummary',
    'ManualTestingGuidance',
    'StructuredWebsiteAudit',
    'ManualTestIdea',
]
