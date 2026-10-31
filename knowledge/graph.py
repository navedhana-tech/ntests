from __future__ import annotations

import heapq
import json
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any

from browser_use.knowledge.db import DatabaseManager
from browser_use.knowledge.views import ActionTransition, ValidationStatus

logger = logging.getLogger(__name__)


class ActionGraph:
    """
    Persistent graph repository and traversal engine over SQLite:
    - Nodes: Website, PageState, Element, ActionTransition
    - Relationships:
        WEBSITE_HAS_STATE,
        STATE_CONTAINS_ELEMENT,
        ACTION_TARGETS_ELEMENT,
        ACTION_TRANSITIONS_TO_STATE
    - Graph traversal:
        Finding paths between page states,
        Cycle detection and bounded traversal,
        Ranking candidate paths by validation confidence and freshness.
    """

    def __init__(self, db_manager: DatabaseManager):
        self.db_manager = db_manager

    @staticmethod
    def _to_transition(row: Any) -> ActionTransition:
        return ActionTransition(
            id=row['id'],
            source_state_id=row['source_state_id'],
            target_state_id=row['target_state_id'],
            action_type=row['action_type'],
            action_params=json.loads(row['action_params_json'] or '{}'),
            target_element_id=row['target_element_id'],
            validation_status=ValidationStatus(row['validation_status']),
            success_count=row['success_count'],
            failure_count=row['failure_count'],
            last_error=row['last_error'],
            preconditions=json.loads(row['preconditions_json'] or '{}'),
            expected_outcome=row['expected_outcome'],
            created_at=row['created_at'],
            last_tested_at=row['last_tested_at'],
        )

    def get_outgoing_transitions(
        self,
        source_state_id: str,
        include_unvalidated: bool = False,
    ) -> list[ActionTransition]:
        """Fetch all action edges leaving source_state_id."""
        query = "SELECT * FROM action_transitions WHERE source_state_id = ?"
        params: list[Any] = [source_state_id]

        if not include_unvalidated:
            query += " AND validation_status != 'failed'"

        with self.db_manager.connection() as conn:
            return [self._to_transition(row) for row in conn.execute(query, params).fetchall()]

    def _walk(
        self,
        source_state_id: str,
        max_depth: int,
        include_unvalidated: bool = False,
    ) -> dict[str, list[ActionTransition]]:
        """
        Shortest path to every state reachable from the source. A state's own actions come first,
        then actions recorded on other states of its route, then URLs, which open from any page.
        Replay preconditions still check each step against the live page.
        """
        with self.db_manager.connection() as conn:
            source = conn.execute("SELECT website_id FROM page_states WHERE id = ?;", (source_state_id,)).fetchone()
            if not source:
                return {source_state_id: []}
            route_of = {
                row['id']: row['url_route']
                for row in conn.execute("SELECT id, url_route FROM page_states WHERE website_id = ?;", (source['website_id'],))
            }
            rows = conn.execute(
                """
                SELECT t.* FROM action_transitions t JOIN page_states p ON p.id = t.source_state_id
                WHERE p.website_id = ? AND (t.validation_status != 'failed' OR ?)
                ORDER BY t.created_at;
                """,
                (source['website_id'], include_unvalidated),
            ).fetchall()

        by_state: dict[str, list[ActionTransition]] = {}
        by_route: dict[str, list[ActionTransition]] = {}
        urls: list[ActionTransition] = []
        for row in rows:
            edge = self._to_transition(row)
            if edge.action_type == 'navigate':
                urls.append(edge)
                continue
            by_state.setdefault(edge.source_state_id, []).append(edge)
            by_route.setdefault(route_of.get(edge.source_state_id, ''), []).append(edge)

        paths: dict[str, list[ActionTransition]] = {source_state_id: []}
        queue = deque([source_state_id])
        while queue:
            state = queue.popleft()
            path = paths[state]
            if len(path) >= max_depth:
                continue
            for edge in [*by_state.get(state, []), *by_route.get(route_of.get(state, ''), []), *urls]:
                target = edge.target_state_id
                if target and target not in paths:
                    paths[target] = [*path, edge]
                    queue.append(target)
        return paths

    def find_path(
        self,
        source_state_id: str,
        target_state_id: str,
        max_depth: int = 8,
        include_unvalidated: bool = False,
    ) -> list[ActionTransition] | None:
        """Returns the shortest valid sequence of ActionTransitions connecting source to target."""
        return self._walk(source_state_id, max_depth, include_unvalidated).get(target_state_id)

    def find_all_reachable_states(
        self,
        source_state_id: str,
        max_depth: int = 5,
    ) -> dict[str, list[ActionTransition]]:
        """Returns mapping: state_id -> shortest path of ActionTransitions, up to max_depth."""
        return self._walk(source_state_id, max_depth)

    def score_path(self, path: list[ActionTransition]) -> float:
        """
        Scores candidate path based on validation history, freshness, and length:
        Higher score = higher confidence.
        """
        if not path:
            return 0.0

        base_score = 100.0
        # Penalize longer paths slightly
        base_score -= (len(path) - 1) * 5.0

        for edge in path:
            # Reward high success ratio
            total_attempts = edge.success_count + edge.failure_count
            if total_attempts > 0:
                success_ratio = edge.success_count / total_attempts
                base_score *= success_ratio

            # Penalize uncertain or stale edges
            if edge.validation_status == ValidationStatus.UNCERTAIN:
                base_score *= 0.7
            elif edge.validation_status == ValidationStatus.STALE:
                base_score *= 0.5
            elif edge.validation_status == ValidationStatus.FAILED:
                base_score = 0.0

        return max(0.0, base_score)

    def mark_edge_stale(self, transition_id: str, error_message: str | None = None) -> None:
        """Marks an edge as stale or failed upon live validation failure."""
        now = datetime.now(timezone.utc)
        with self.db_manager.connection() as conn:
            conn.execute(
                """
                UPDATE action_transitions
                SET validation_status = 'stale', failure_count = failure_count + 1,
                    last_error = ?, last_tested_at = ?
                WHERE id = ?;
                """,
                (error_message, now, transition_id),
            )
            conn.commit()
