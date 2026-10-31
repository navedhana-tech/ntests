from __future__ import annotations

import re

import logging
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, PageState, ValidationStatus

logger = logging.getLogger(__name__)


class HybridRetrievalResult(BaseModel):
    """Structured result returned by Hybrid RAG Retriever."""
    target_state_id: str
    target_url: str
    target_title: str
    workflow_path: list[ActionTransition] = Field(default_factory=list)
    ranking_score: float = 0.0
    match_type: Literal['exact', 'lexical', 'semantic', 'graph'] = 'semantic'
    provenance: str = ''
    warnings: list[str] = Field(default_factory=list)

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @property
    def path(self) -> list[ActionTransition]:
        return self.workflow_path

    @property
    def score(self) -> float:
        return self.ranking_score


_STOP_WORDS = {
    'about', 'and', 'for', 'from', 'into', 'page', 'that', 'the', 'then', 'this', 'with', 'website', 'site',
    'your', 'explore', 'exploration', 'systematically', 'collect', 'state', 'evidence', 'test', 'check',
}


def _query_keywords(query: str) -> list[str]:
    """The words of a task that can identify a page. URLs only say which site, not which page."""
    text = re.sub(r'https?://\S+', ' ', query.lower())
    return sorted({w for w in re.findall(r'[a-z0-9]+', text) if len(w) > 2 and w not in _STOP_WORDS})


class HybridRAGRetriever:
    """
    Unifies exact DB lookup, lexical keyword matching, vector similarity,
    and graph traversal into a deterministic workflow retriever.
    """

    def __init__(self, knowledge_store: WebsiteKnowledgeStore):
        self.store = knowledge_store
        self.graph = knowledge_store.graph
        self.vector_index = knowledge_store.vector_index

    def retrieve(
        self,
        current_state_id: str | None = None,
        task_query: str | None = None,
        website_id: str | None = None,
        goal_url: str | None = None,
        max_results: int = 3,
        *,
        task: str | None = None,
        current_state: PageState | None = None,
        top_k: int | None = None,
        **kwargs: Any,
    ) -> list[HybridRetrievalResult]:
        """
        Retrieves candidate target states and plans workflow paths from current_state_id.
        Combines:
        1. Exact goal URL match (prioritized)
        2. Vector semantic search
        3. Lexical matching against page titles and control names
        4. ActionGraph pathfinding to link current state to candidate targets
        """
        if task is not None:
            task_query = task
        if current_state is not None:
            current_state_id = current_state.id
            website_id = current_state.website_id
        if top_k is not None:
            max_results = top_k

        if not current_state_id or not task_query or not website_id:
            logger.warning(
                f"Missing required parameters for retrieve: current_state_id={current_state_id}, "
                f"task_query={task_query}, website_id={website_id}"
            )
            return []

        results: list[HybridRetrievalResult] = []
        candidates: dict[str, dict[str, Any]] = {}  # state_id -> metadata

        # 1. Exact URL / Route match
        if goal_url:
            parsed = urlparse(goal_url)
            route = parsed.path.rstrip('/') or '/'
            with self.store.db_manager.connection() as conn:
                cur = conn.execute(
                    "SELECT * FROM page_states WHERE website_id = ? AND url_route = ?;",
                    (website_id, route),
                )
                for row in cur.fetchall():
                    candidates[row['id']] = {
                        'score': 1.0,
                        'match_type': 'exact',
                        'provenance': f"Exact route match on '{route}'",
                        'bonus': 35.0,
                    }

        # 2. Vector Semantic Retrieval
        semantic_matches = self.vector_index.query_states(
            query=task_query,
            website_id=website_id,
            top_k=5,
            similarity_threshold=0.25,
        )
        for state_id, sim_score in semantic_matches:
            if state_id not in candidates or sim_score > candidates[state_id]['score']:
                candidates[state_id] = {
                    'score': sim_score,
                    'match_type': 'semantic',
                    'provenance': f"Semantic similarity score: {sim_score:.2f}",
                    'bonus': 0.0,
                }

        # 3. Lexical matching across titles, routes and control names
        keywords = _query_keywords(task_query)
        if keywords:
            with self.store.db_manager.connection() as conn:
                pages: dict[str, dict[str, set[str]]] = {}
                for kw in keywords:
                    pattern = f'%{kw}%'
                    for row in conn.execute(
                        "SELECT id FROM page_states WHERE website_id = ? AND (LOWER(title) LIKE ? OR LOWER(url_route) LIKE ?);",
                        (website_id, pattern, pattern),
                    ):
                        pages.setdefault(row['id'], {'page': set(), 'control': set()})['page'].add(kw)
                    for row in conn.execute(
                        """
                        SELECT DISTINCT e.state_id FROM elements e JOIN page_states p ON p.id = e.state_id
                        WHERE p.website_id = ? AND LOWER(e.ax_name) LIKE ?;
                        """,
                        (website_id, pattern),
                    ):
                        pages.setdefault(row['state_id'], {'page': set(), 'control': set()})['control'].add(kw)

            for sid, hits in pages.items():
                # A word in the page's title or route counts for more than one on a control
                coverage = (len(hits['page']) + 0.6 * len(hits['control'] - hits['page'])) / len(keywords)
                if sid not in candidates:
                    candidates[sid] = {
                        'score': 0.0,
                        'match_type': 'lexical',
                        'provenance': f"Matched {sorted(hits['page'] | hits['control'])}",
                        'bonus': 0.0,
                    }
                candidates[sid]['score'] = min(1.0, candidates[sid]['score'] + coverage)
                candidates[sid]['bonus'] = candidates[sid].get('bonus', 0.0) + 15.0 * coverage

        # 3. Graph Pathfinding from Current State to Candidates
        for target_state_id, cand_meta in candidates.items():
            target_state = self.store.get_state_by_id(target_state_id)
            if not target_state:
                continue

            path: list[ActionTransition] = []
            warnings: list[str] = []

            if current_state_id == target_state_id:
                # Already at this state, neutral graph score
                graph_score = 10.0
                path = []
            else:
                found_path = self.graph.find_path(
                    source_state_id=current_state_id,
                    target_state_id=target_state_id,
                    max_depth=8,
                )
                if found_path is None:
                    # Check route equivalence from same website and url_route
                    curr_state = self.store.get_state_by_id(current_state_id)
                    if curr_state:
                        with self.store.db_manager.connection() as conn:
                            cur = conn.execute(
                                "SELECT id FROM page_states WHERE website_id = ? AND url_route = ? AND id != ?;",
                                (website_id, curr_state.url_route, current_state_id),
                            )
                            for alt_row in cur.fetchall():
                                alt_path = self.graph.find_path(
                                    source_state_id=alt_row['id'],
                                    target_state_id=target_state_id,
                                    max_depth=8,
                                )
                                if alt_path is not None:
                                    found_path = alt_path
                                    warnings.append(f"Used route-equivalent path from {curr_state.url_route}")
                                    break

                if found_path is None:
                    # Target exists but no known path from current state
                    warnings.append(f"No direct validated path found from current state to {target_state.url_route}")
                    graph_score = 5.0
                else:
                    path = found_path
                    graph_score = self.graph.score_path(path)

            # Check for stale transitions in path
            for step in path:
                status_val = step.validation_status.value if hasattr(step.validation_status, 'value') else str(step.validation_status)
                if status_val == 'stale':
                    warnings.append(f"Action '{step.action_type}' was previously marked stale")

            # Final composite score (0 - 100)
            composite_score = (cand_meta['score'] * 60.0) + (graph_score * 0.1) + cand_meta.get('bonus', 0.0)

            results.append(
                HybridRetrievalResult(
                    target_state_id=target_state_id,
                    target_url=target_state.url_full,
                    target_title=target_state.title,
                    workflow_path=path,
                    ranking_score=round(composite_score, 2),
                    match_type=cand_meta['match_type'],
                    provenance=cand_meta['provenance'],
                    warnings=warnings,
                )
            )

        # Sort descending by composite ranking score
        results.sort(key=lambda r: r.ranking_score, reverse=True)
        return results[:max_results]
