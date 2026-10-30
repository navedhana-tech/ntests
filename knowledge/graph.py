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

        transitions = []
        with self.db_manager.connection() as conn:
            cur = conn.execute(query, params)
            for row in cur.fetchall():
                transitions.append(
                    ActionTransition(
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
                )
        return transitions

    def find_path(
        self,
        source_state_id: str,
        target_state_id: str,
        max_depth: int = 8,
        include_unvalidated: bool = False,
    ) -> list[ActionTransition] | None:
        """
        BFS pathfinding between page states with cycle detection and bounded depth.
        Returns the shortest valid sequence of ActionTransitions connecting source to target.
        """
        if source_state_id == target_state_id:
            return []

        # Queue contains (current_state_id, path_of_transitions)
        queue: deque[tuple[str, list[ActionTransition]]] = deque([(source_state_id, [])])
        visited: set[str] = {source_state_id}

        while queue:
            current_state, path = queue.popleft()

            if len(path) >= max_depth:
                continue

            outgoing = self.get_outgoing_transitions(current_state, include_unvalidated=include_unvalidated)
            for edge in outgoing:
                next_state = edge.target_state_id
                if not next_state:
                    continue

                if next_state == target_state_id:
                    return path + [edge]

                if next_state not in visited:
                    visited.add(next_state)
                    queue.append((next_state, path + [edge]))

        return None

    def find_all_reachable_states(
        self,
        source_state_id: str,
        max_depth: int = 5,
    ) -> dict[str, list[ActionTransition]]:
        """
        Traverses all reachable states from source_state_id up to max_depth.
        Returns mapping: state_id -> shortest path of ActionTransitions.
        """
        reachable: dict[str, list[ActionTransition]] = {source_state_id: []}
        queue: deque[tuple[str, list[ActionTransition]]] = deque([(source_state_id, [])])
        visited: set[str] = {source_state_id}

        while queue:
            current_state, path = queue.popleft()

            if len(path) >= max_depth:
                continue

            for edge in self.get_outgoing_transitions(current_state):
                next_state = edge.target_state_id
                if not next_state or next_state in visited:
                    continue

                visited.add(next_state)
                next_path = path + [edge]
                reachable[next_state] = next_path
                queue.append((next_state, next_path))

        return reachable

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
