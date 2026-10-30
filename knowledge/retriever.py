from __future__ import annotations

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
            similarity_threshold=0.35,
        )
        for state_id, sim_score in semantic_matches:
            if state_id not in candidates or sim_score > candidates[state_id]['score']:
                candidates[state_id] = {
                    'score': sim_score,
                    'match_type': 'semantic',
                    'provenance': f"Semantic similarity score: {sim_score:.2f}",
                    'bonus': 0.0,
                }

        # 3. Lexical Keyword Matching across titles, routes, and element descriptors
        keywords = [w.lower().strip() for w in task_query.replace('/', ' ').replace('-', ' ').split() if len(w.strip()) > 3]
        if keywords:
            with self.store.db_manager.connection() as conn:
                for kw in keywords:
                    cur = conn.execute(
                        "SELECT id, url_route, title FROM page_states WHERE website_id = ? AND (LOWER(title) LIKE ? OR LOWER(url_route) LIKE ?);",
                        (website_id, f'%{kw}%', f'%{kw}%'),
                    )
                    for row in cur.fetchall():
                        sid = row['id']
                        if sid not in candidates:
                            candidates[sid] = {
                                'score': 0.75,
                                'match_type': 'lexical',
                                'provenance': f"Lexical match on '{kw}' in '{row['title']}'",
                                'bonus': 15.0,
                            }
                        else:
                            candidates[sid]['bonus'] = candidates[sid].get('bonus', 0.0) + 15.0
                            candidates[sid]['score'] = min(1.0, candidates[sid]['score'] + 0.15)

        # 4. ActionGraph Reachable Destination Discovery
        reachable_states = self.graph.find_all_reachable_states(current_state_id, max_depth=8)
        # If no reachable states from exact state ID, check states on the same route
        if not reachable_states and current_state_id:
            curr_state = self.store.get_state_by_id(current_state_id)
            if curr_state:
                with self.store.db_manager.connection() as conn:
                    cur = conn.execute(
                        "SELECT id FROM page_states WHERE website_id = ? AND url_route = ? AND id != ?;",
                        (website_id, curr_state.url_route, current_state_id),
                    )
                    for alt_row in cur.fetchall():
                        alt_reachable = self.graph.find_all_reachable_states(alt_row['id'], max_depth=8)
                        for r_state_id, r_path in alt_reachable.items():
                            if r_state_id not in reachable_states:
                                reachable_states[r_state_id] = r_path

        for r_state_id, r_path in reachable_states.items():
            if r_state_id != current_state_id and r_state_id not in candidates and r_path:
                candidates[r_state_id] = {
                    'score': 0.65,
                    'match_type': 'graph',
                    'provenance': f"Graph reachable workflow ({len(r_path)} transitions)",
                    'bonus': 10.0,
                }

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
            composite_score = (cand_meta['score'] * 40.0) + (graph_score * 0.4) + cand_meta.get('bonus', 0.0)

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
