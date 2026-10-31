from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from browser_use.knowledge.db import (
    CURRENT_SCHEMA_VERSION,
    DatabaseManager,
)
from browser_use.knowledge.identity import (
    LogicalElementMatcher,
    MatchDecision,
    extract_stable_attributes,
    generate_locator_candidates,
)
from browser_use.knowledge.snapshot import SnapshotStorage, compute_structural_fingerprint
from browser_use.knowledge.views import (
    ActionTransition,
    AutomationTransitionView,
    CompilationStatus,
    ElementDescriptor,
    ExecutionAttemptRecord,
    ExecutionLifecycleStatus,
    ExplorationRun,
    FailureClassification,
    LocatorCandidate,
    LocatorStrategy,
    LocatorValidation,
    LocatorValidationStatus,
    LogicalElement,
    ManualTestingCatalogView,
    ObservationDataset,
    OutcomeVerificationRecord,
    OutcomeVerificationStatus,
    PageState,
    PreconditionEvaluationStatus,
    RankedLocatorCandidate,
    ReplayPreconditionEvaluationRecord,
    RuntimeValidationResult,
    TestCompilationRecord,
    ValidationStatus,
    VerificationMethod,
    WebsiteIdentity,
    WebsiteReliabilityReport,
    can_transition_execution_state,
)

logger = logging.getLogger(__name__)


def _parse_db_datetime(val: Any) -> datetime | None:
    """Safely converts SQLite TIMESTAMP string or datetime object to datetime."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            try:
                dt = datetime.fromisoformat(val.replace(' ', 'T'))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except Exception:
                return None
    return None


class WebsiteKnowledgeStore:
    """
    Unified persistence interface for website exploration:
    - Websites and environment identities
    - Deduplicated Page States with structural fingerprints
    - Normalized element descriptors and locators
    - Validated transitions and outcomes
    - Versioned, sanitized JSON snapshots
    - Exploration runs and validation histories
    """

    def __init__(
        self,
        storage_dir: str | Path | None = None,
        enable_vector: bool = True,
        allow_prod_migration: bool = False,
        auto_migrate: bool = True,
        environment: str | None = None,
        target_schema_version: int = CURRENT_SCHEMA_VERSION,
    ):
        if storage_dir is None:
            project_dir = Path(__file__).resolve().parent.parent
            storage_dir = project_dir / 'data' / 'knowledge'
        self.storage_dir = Path(storage_dir).resolve()
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.environment = environment or os.environ.get("BROWSER_USE_ENV", "development")

        self.db_manager = DatabaseManager(
            self.storage_dir / 'knowledge.db',
            allow_prod_migration=allow_prod_migration,
            auto_migrate=auto_migrate,
            target_version=target_schema_version,
        )
        self.snapshot_storage = SnapshotStorage(self.storage_dir / 'snapshots')
        from browser_use.knowledge.graph import ActionGraph
        from browser_use.knowledge.vector import LocalEmbeddingEngine, VectorIndex
        from browser_use.knowledge.retriever import HybridRAGRetriever
        self.graph = ActionGraph(self.db_manager)
        self.vector_index = VectorIndex(self.db_manager, LocalEmbeddingEngine(enabled=enable_vector))
        self.retriever = HybridRAGRetriever(self)

        from browser_use.knowledge.query import (
            AnalyzerQueryInterface,
            AutomationQueryInterface,
            ManualTestingQueryInterface,
        )
        self.automation_query = AutomationQueryInterface(self)
        self.manual_testing_query = ManualTestingQueryInterface(self)
        self.analyzer_query = AnalyzerQueryInterface(self)

        from browser_use.knowledge.consumers import (
            AutomationTestConsumer,
            ManualTestingConsumer,
            WebsiteAnalyzerConsumer,
        )
        self.automation_consumer = AutomationTestConsumer(self)
        self.manual_testing_consumer = ManualTestingConsumer(self)
        self.analyzer_consumer = WebsiteAnalyzerConsumer(self)

    @property
    def db(self) -> DatabaseManager:
        """Alias property for db_manager."""
        return self.db_manager

    # ==========================================
    # 1. Websites & Environments
    # ==========================================
    def get_or_create_website(self, origin_or_url: str, environment: str = 'production') -> WebsiteIdentity:
        """Finds or registers a website by normalized origin and environment."""
        parsed = urlparse(origin_or_url)
        origin = f"{parsed.scheme}://{parsed.netloc}".rstrip('/')
        domain = parsed.netloc.split(':')[0]

        with self.db_manager.connection() as conn:
            cur = conn.execute(
                "SELECT * FROM websites WHERE origin = ? AND environment = ?;",
                (origin, environment),
            )
            row = cur.fetchone()
            if row:
                now = datetime.now(timezone.utc)
                conn.execute(
                    "UPDATE websites SET updated_at = ? WHERE id = ?;",
                    (now, row['id']),
                )
                conn.commit()
                return WebsiteIdentity(
                    id=row['id'],
                    domain=row['domain'],
                    origin=row['origin'],
                    environment=row['environment'],
                    created_at=row['created_at'],
                    updated_at=now,
                )

            website_id = str(uuid4())
            now = datetime.now(timezone.utc)
            conn.execute(
                """
                INSERT INTO websites (id, domain, origin, environment, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (website_id, domain, origin, environment, now, now),
            )
            conn.commit()

        return WebsiteIdentity(
            id=website_id,
            domain=domain,
            origin=origin,
            environment=environment,
            created_at=now,
            updated_at=now,
        )

    def get_website_by_id(self, website_id: str) -> WebsiteIdentity | None:
        """Fetch website record by ID."""
        with self.db_manager.connection() as conn:
            cur = conn.execute("SELECT * FROM websites WHERE id = ?;", (website_id,))
            row = cur.fetchone()
            if row:
                return WebsiteIdentity(
                    id=row['id'],
                    domain=row['domain'],
                    origin=row['origin'],
                    environment=row['environment'],
                    created_at=row['created_at'],
                    updated_at=row['updated_at'],
                )
        return None

    # ==========================================
    # 2. Page States & Elements
    # ==========================================
    def record_page_state(
        self,
        website_id: str,
        url: str,
        title: str,
        interactive_elements: list[dict[str, Any]],
        landmarks: list[str] | None = None,
        form_structures: list[dict[str, Any]] | None = None,
        page_info: dict[str, Any] | None = None,
        browser_errors: list[str] | None = None,
        pending_network_requests: list[dict[str, Any]] | None = None,
        recent_events: str | None = None,
        screenshot_path: str | None = None,
        tabs: list[dict[str, Any]] | None = None,
        active_tab_id: str | None = None,
        is_challenge_state: bool = False,
    ) -> PageState:
        """
        Record a page state observation. If the structural fingerprint already exists,
        increment visit count and update last_seen_at without creating duplicate rows.
        """
        parsed = urlparse(url)
        route_path = parsed.path.rstrip('/') or '/'
        struct_hash = compute_structural_fingerprint(
            url=url,
            title=title,
            interactive_elements=interactive_elements,
            landmarks=landmarks,
        )

        from browser_use.exploration.state_identity import CanonicalStateIdentityBuilder
        canonical = CanonicalStateIdentityBuilder.build(
            url=url,
            title=title,
            interactive_elements=interactive_elements,
            landmarks=landmarks,
        )
        canonical_id = canonical.canonical_id
        ui_ctx_json = canonical.ui_context.model_dump_json()

        with self.db_manager.connection() as conn:
            cur = conn.execute("PRAGMA table_info(page_states);")
            cols = {row['name'] for row in cur.fetchall()}

            cur = conn.execute(
                "SELECT * FROM page_states WHERE website_id = ? AND structural_hash = ?;",
                (website_id, struct_hash),
            )
            existing = cur.fetchone()
            now = datetime.now(timezone.utc)

            if existing:
                state_id = existing['id']
                if 'canonical_id' in cols:
                    conn.execute(
                        """
                        UPDATE page_states
                        SET visit_count = visit_count + 1, last_seen_at = ?, url_full = ?, title = ?,
                            canonical_id = COALESCE(canonical_id, ?),
                            canonical_fingerprint = COALESCE(canonical_fingerprint, ?),
                            ui_context_json = ?
                        WHERE id = ?;
                        """,
                        (now, url, title, canonical_id, canonical_id, ui_ctx_json, state_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE page_states
                        SET visit_count = visit_count + 1, last_seen_at = ?, url_full = ?, title = ?
                        WHERE id = ?;
                        """,
                        (now, url, title, state_id),
                    )

                # Re-ingest observations for existing page state if provided
                if interactive_elements:
                    self._ingest_element_observations(
                        conn=conn,
                        state_id=state_id,
                        website_id=website_id,
                        url=url,
                        interactive_elements=interactive_elements,
                        now=now,
                    )
                conn.commit()

                return PageState(
                    id=state_id,
                    website_id=existing['website_id'],
                    url_route=existing['url_route'],
                    url_full=url,
                    title=title,
                    structural_hash=existing['structural_hash'],
                    content_hash=existing['content_hash'],
                    snapshot_path=existing['snapshot_path'],
                    created_at=existing['created_at'],
                    last_seen_at=now,
                    visit_count=existing['visit_count'] + 1,
                    canonical_id=canonical_id,
                    canonical_fingerprint=canonical_id[:16] if canonical_id else None,
                    ui_context_json=ui_ctx_json,
                )

            # New unique state
            state_id = str(uuid4())
            snapshot, snapshot_path = self.snapshot_storage.save_snapshot(
                website_id=website_id,
                state_id=state_id,
                url=url,
                title=title,
                interactive_elements=interactive_elements,
                landmarks=landmarks,
                form_structures=form_structures,
                page_info=page_info,
                browser_errors=browser_errors,
                pending_network_requests=pending_network_requests,
                recent_events=recent_events,
                screenshot_path=screenshot_path,
                tabs=tabs,
                active_tab_id=active_tab_id,
                is_challenge_state=is_challenge_state,
            )

            if 'canonical_id' in cols:
                conn.execute(
                    """
                    INSERT INTO page_states (
                        id, website_id, url_route, url_full, title, structural_hash, content_hash,
                        snapshot_path, created_at, last_seen_at, visit_count,
                        canonical_id, canonical_fingerprint, ui_context_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?);
                    """,
                    (
                        state_id,
                        website_id,
                        route_path,
                        url,
                        title,
                        struct_hash,
                        snapshot.content_hash,
                        str(snapshot_path),
                        now,
                        now,
                        canonical_id,
                        canonical_id[:16] if canonical_id else None,
                        ui_ctx_json,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO page_states (
                        id, website_id, url_route, url_full, title, structural_hash, content_hash,
                        snapshot_path, created_at, last_seen_at, visit_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1);
                    """,
                    (
                        state_id,
                        website_id,
                        route_path,
                        url,
                        title,
                        struct_hash,
                        snapshot.content_hash,
                        str(snapshot_path),
                        now,
                        now,
                    ),
                )

            # Ingest normalized elements through observation pipeline
            if interactive_elements:
                self._ingest_element_observations(
                    conn=conn,
                    state_id=state_id,
                    website_id=website_id,
                    url=url,
                    interactive_elements=interactive_elements,
                    now=now,
                )

            conn.commit()

        created_state = PageState(
            id=state_id,
            website_id=website_id,
            url_route=route_path,
            url_full=url,
            title=title,
            structural_hash=struct_hash,
            content_hash=snapshot.content_hash,
            snapshot_path=str(snapshot_path),
            created_at=now,
            last_seen_at=now,
            visit_count=1,
            canonical_id=canonical_id,
            canonical_fingerprint=canonical_id[:16] if canonical_id else None,
            ui_context_json=ui_ctx_json,
        )

        # Incrementally index vector representation
        try:
            elements_list = self.get_elements_for_state(state_id)
            self.vector_index.index_page_state(created_state, elements_list)
        except Exception as e:
            logger.warning(f"Vector indexing failed for state {state_id}: {e}")

        return created_state

    def semantic_search_states(
        self,
        query: str,
        website_id: str | None = None,
        top_k: int = 5,
        similarity_threshold: float = 0.4,
    ) -> list[tuple[PageState, float]]:
        """Semantic search for page states matching a natural language task/intent."""
        matches = self.vector_index.query_states(
            query=query,
            website_id=website_id,
            top_k=top_k,
            similarity_threshold=similarity_threshold,
        )
        results = []
        for state_id, score in matches:
            state = self.get_state_by_id(state_id)
            if state:
                results.append((state, score))
        return results

    def get_state_by_id(self, state_id: str) -> PageState | None:
        """Fetch PageState by ID."""
        with self.db_manager.connection() as conn:
            cur = conn.execute("SELECT * FROM page_states WHERE id = ?;", (state_id,))
            row = cur.fetchone()
            if row:
                cols = row.keys() if hasattr(row, 'keys') else []
                return PageState(
                    id=row['id'],
                    website_id=row['website_id'],
                    url_route=row['url_route'],
                    url_full=row['url_full'],
                    title=row['title'],
                    structural_hash=row['structural_hash'],
                    content_hash=row['content_hash'],
                    snapshot_path=row['snapshot_path'],
                    created_at=row['created_at'],
                    last_seen_at=row['last_seen_at'],
                    visit_count=row['visit_count'],
                    canonical_id=row['canonical_id'] if 'canonical_id' in cols else None,
                    canonical_fingerprint=row['canonical_fingerprint'] if 'canonical_fingerprint' in cols else None,
                    ui_context_json=row['ui_context_json'] if 'ui_context_json' in cols else None,
                )
        return None

    def get_states_by_canonical_id(self, website_id: str, canonical_id: str) -> list[PageState]:
        """Fetch all PageStates sharing a canonical state identity within a website."""
        states = []
        with self.db_manager.connection() as conn:
            cur = conn.execute(
                "SELECT * FROM page_states WHERE website_id = ? AND canonical_id = ? ORDER BY visit_count DESC;",
                (website_id, canonical_id),
            )
            for row in cur.fetchall():
                cols = row.keys() if hasattr(row, 'keys') else []
                states.append(
                    PageState(
                        id=row['id'],
                        website_id=row['website_id'],
                        url_route=row['url_route'],
                        url_full=row['url_full'],
                        title=row['title'],
                        structural_hash=row['structural_hash'],
                        content_hash=row['content_hash'],
                        snapshot_path=row['snapshot_path'],
                        created_at=row['created_at'],
                        last_seen_at=row['last_seen_at'],
                        visit_count=row['visit_count'],
                        canonical_id=row['canonical_id'] if 'canonical_id' in cols else None,
                        canonical_fingerprint=row['canonical_fingerprint'] if 'canonical_fingerprint' in cols else None,
                        ui_context_json=row['ui_context_json'] if 'ui_context_json' in cols else None,
                    )
                )
        return states

    def get_transitions_by_canonical_source(self, canonical_id: str) -> list[ActionTransition]:
        """Fetch all action transitions whose source state shares the specified canonical identity."""
        transitions = []
        with self.db_manager.connection() as conn:
            cur = conn.execute(
                """
                SELECT at.* FROM action_transitions at
                JOIN page_states ps ON at.source_state_id = ps.id
                WHERE ps.canonical_id = ?;
                """,
                (canonical_id,),
            )
            for row in cur.fetchall():
                transitions.append(self._row_to_transition(row))
        return transitions

    def get_elements_for_state(self, state_id: str) -> list[ElementDescriptor]:
        """Fetch all interactive elements for a page state."""
        elements = []
        with self.db_manager.connection() as conn:
            cur = conn.execute("SELECT * FROM elements WHERE state_id = ?;", (state_id,))
            for row in cur.fetchall():
                row_keys = row.keys()
                elem_kwargs = {
                    'id': row['id'],
                    'state_id': row['state_id'],
                    'tag_name': row['tag_name'],
                    'role': row['role'],
                    'ax_name': row['ax_name'],
                    'text_content': row['text_content'],
                    'selector_candidates': json.loads(row['selector_candidates_json'] or '[]'),
                    'attributes': json.loads(row['attributes_json'] or '{}'),
                    'is_interactive': bool(row['is_interactive']),
                    'bounding_box': json.loads(row['bounding_box_json']) if row['bounding_box_json'] else None,
                }
                if 'logical_element_id' in row_keys:
                    elem_kwargs['logical_element_id'] = row['logical_element_id']
                if 'is_visible' in row_keys and row['is_visible'] is not None:
                    elem_kwargs['is_visible'] = bool(row['is_visible'])
                else:
                    elem_kwargs['is_visible'] = None
                if 'is_enabled' in row_keys and row['is_enabled'] is not None:
                    elem_kwargs['is_enabled'] = bool(row['is_enabled'])
                else:
                    elem_kwargs['is_enabled'] = None
                if 'observed_at' in row_keys and row['observed_at']:
                    elem_kwargs['observed_at'] = _parse_db_datetime(row['observed_at'])
                elements.append(ElementDescriptor(**elem_kwargs))
        return elements

    def _ingest_element_observations(
        self,
        conn: Any,
        state_id: str,
        website_id: str,
        url: str,
        interactive_elements: list[dict[str, Any]],
        now: datetime,
    ) -> list[ElementDescriptor]:
        """Ingests element observations, evaluates logical identity, and generates locator candidates."""
        from browser_use.knowledge.snapshot import sanitize_dict_data

        # Check if logical_elements table exists (v2 schema)
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='logical_elements';")
        has_logical_registry = cur.fetchone() is not None

        matcher: LogicalElementMatcher | None = None
        if has_logical_registry:
            cur = conn.execute(
                "SELECT * FROM logical_elements WHERE website_id = ?;",
                (website_id,),
            )
            existing_logical = []
            for r in cur.fetchall():
                created_at = _parse_db_datetime(r['created_at'])
                updated_at = _parse_db_datetime(r['updated_at'])
                existing_logical.append(
                    LogicalElement(
                        id=r['id'],
                        website_id=r['website_id'],
                        element_key=r['element_key'],
                        tag_name=r['tag_name'],
                        role=r['role'],
                        ax_name=r['ax_name'],
                        route=r['route'] or '',
                        component_context=r['component_context'],
                        stable_attributes=json.loads(r['stable_attributes_json'] or '{}'),
                        first_observed_state_id=r['first_observed_state_id'],
                        created_at=created_at or now,
                        updated_at=updated_at or now,
                    )
                )
            matcher = LogicalElementMatcher(existing_logical)

        descriptors: list[ElementDescriptor] = []
        for elem in interactive_elements:
            sanitized_elem = sanitize_dict_data(elem)
            raw_elem_id = elem.get('id') or (f"elem_{elem.get('index')}" if elem.get('index') is not None else str(uuid4()))
            elem_id = f"{state_id}_{raw_elem_id}" if not str(raw_elem_id).startswith(state_id) else str(raw_elem_id)
            elem['id'] = elem_id
            tag_name = elem.get('tag_name') or 'unknown'
            role = elem.get('role')
            ax_name = elem.get('ax_name')
            text_content = sanitized_elem.get('text_content')
            selectors_json = json.dumps(elem.get('selector_candidates') or [])
            attrs_json = json.dumps(sanitized_elem.get('attributes') or {})
            is_interactive = bool(elem.get('is_interactive', True))
            bbox_json = json.dumps(elem.get('bounding_box')) if elem.get('bounding_box') else None

            # Correct unknown observation properties: nullable when not measured
            is_visible = bool(elem['is_visible']) if elem.get('is_visible') is not None else None
            is_enabled = bool(elem['is_enabled']) if elem.get('is_enabled') is not None else None

            logical_element_id: str | None = None
            if has_logical_registry and matcher is not None:
                match_decision = matcher.evaluate(
                    candidate_elem=sanitized_elem,
                    website_id=website_id,
                    url_or_route=url,
                    component_context=elem.get('component_context'),
                )

                if match_decision.decision == MatchDecision.MATCH:
                    logical_element_id = match_decision.logical_element_id
                    conn.execute(
                        "UPDATE logical_elements SET updated_at = ? WHERE id = ?;",
                        (now, logical_element_id),
                    )
                elif match_decision.decision == MatchDecision.NEW_LOGICAL_ELEMENT:
                    logical_element_id = f"lelem_{uuid4()}"
                    clean_route = urlparse(url).path.rstrip('/') or '/'
                    stable_attrs = extract_stable_attributes(sanitized_elem.get('attributes'))
                    new_le = LogicalElement(
                        id=logical_element_id,
                        website_id=website_id,
                        element_key=match_decision.element_key,
                        tag_name=tag_name,
                        role=role,
                        ax_name=ax_name,
                        route=clean_route,
                        component_context=elem.get('component_context'),
                        stable_attributes=stable_attrs,
                        first_observed_state_id=state_id,
                        created_at=now,
                        updated_at=now,
                    )
                    conn.execute(
                        """
                        INSERT INTO logical_elements (
                            id, website_id, element_key, tag_name, role, ax_name,
                            route, component_context, stable_attributes_json,
                            first_observed_state_id, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            new_le.id,
                            new_le.website_id,
                            new_le.element_key,
                            new_le.tag_name,
                            new_le.role,
                            new_le.ax_name,
                            new_le.route,
                            new_le.component_context,
                            json.dumps(new_le.stable_attributes),
                            new_le.first_observed_state_id,
                            now,
                            now,
                        ),
                    )
                    matcher.register_logical_element(new_le)
                else:
                    # AMBIGUOUS or UNLINKED: leave logical_element_id as None
                    logical_element_id = None

            if has_logical_registry:
                conn.execute(
                    """
                    INSERT INTO elements (
                        id, state_id, tag_name, role, ax_name, text_content,
                        selector_candidates_json, attributes_json, is_interactive, bounding_box_json,
                        logical_element_id, is_visible, is_enabled, observed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        tag_name = excluded.tag_name, role = excluded.role, ax_name = excluded.ax_name,
                        text_content = excluded.text_content,
                        selector_candidates_json = excluded.selector_candidates_json,
                        attributes_json = excluded.attributes_json,
                        is_interactive = excluded.is_interactive,
                        bounding_box_json = excluded.bounding_box_json,
                        logical_element_id = excluded.logical_element_id,
                        is_visible = excluded.is_visible, is_enabled = excluded.is_enabled,
                        observed_at = excluded.observed_at;
                    """,
                    (
                        elem_id,
                        state_id,
                        tag_name,
                        role,
                        ax_name,
                        text_content,
                        selectors_json,
                        attrs_json,
                        is_interactive,
                        bbox_json,
                        logical_element_id,
                        is_visible,
                        is_enabled,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO elements (
                        id, state_id, tag_name, role, ax_name, text_content,
                        selector_candidates_json, attributes_json, is_interactive, bounding_box_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        tag_name = excluded.tag_name, role = excluded.role, ax_name = excluded.ax_name,
                        text_content = excluded.text_content,
                        selector_candidates_json = excluded.selector_candidates_json,
                        attributes_json = excluded.attributes_json,
                        is_interactive = excluded.is_interactive,
                        bounding_box_json = excluded.bounding_box_json;
                    """,
                    (
                        elem_id,
                        state_id,
                        tag_name,
                        role,
                        ax_name,
                        text_content,
                        selectors_json,
                        attrs_json,
                        is_interactive,
                        bbox_json,
                    ),
                )

            # Generate and persist locator candidates if table exists
            if has_logical_registry:
                candidates = generate_locator_candidates(
                    observation_id=elem_id,
                    website_id=website_id,
                    tag_name=tag_name,
                    role=role,
                    ax_name=ax_name,
                    attributes=sanitized_elem.get('attributes') or {},
                    selector_candidates=elem.get('selector_candidates') or [],
                    logical_element_id=logical_element_id,
                )
                for cand in candidates:
                    cur = conn.execute(
                        "SELECT id FROM locator_candidates WHERE observation_id = ? AND strategy = ? AND value = ?;",
                        (elem_id, cand.strategy.value, cand.value),
                    )
                    if not cur.fetchone():
                        conn.execute(
                            """
                            INSERT INTO locator_candidates (
                                id, logical_element_id, observation_id, website_id,
                                strategy, value, playwright_snippet, validation_status,
                                confidence_score, last_validated_at, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                cand.id,
                                cand.logical_element_id,
                                cand.observation_id,
                                cand.website_id,
                                cand.strategy.value,
                                cand.value,
                                cand.playwright_snippet,
                                cand.validation_status.value,
                                cand.confidence_score,
                                cand.last_validated_at,
                                now,
                            ),
                        )

            descriptors.append(
                ElementDescriptor(
                    id=elem_id,
                    state_id=state_id,
                    tag_name=tag_name,
                    role=role,
                    ax_name=ax_name,
                    text_content=text_content,
                    selector_candidates=elem.get('selector_candidates') or [],
                    attributes=sanitized_elem.get('attributes') or {},
                    is_interactive=is_interactive,
                    bounding_box=elem.get('bounding_box'),
                    logical_element_id=logical_element_id,
                    is_visible=is_visible,
                    is_enabled=is_enabled,
                    observed_at=now,
                )
            )

        return descriptors

    def ingest_element_observations(
        self,
        state_id: str,
        website_id: str,
        url: str,
        interactive_elements: list[dict[str, Any]],
    ) -> list[ElementDescriptor]:
        """Ingests element observations for a page state in a dedicated transaction."""
        now = datetime.now(timezone.utc)
        with self.db_manager.connection() as conn:
            descriptors = self._ingest_element_observations(
                conn=conn,
                state_id=state_id,
                website_id=website_id,
                url=url,
                interactive_elements=interactive_elements,
                now=now,
            )
            conn.commit()
            return descriptors

    # ==========================================
    # 2b. Logical Elements & Locator Registry
    # ==========================================
    def get_logical_element(self, logical_element_id: str) -> LogicalElement | None:
        """Retrieves a logical element by ID (read-only)."""
        with self.db_manager.connection() as conn:
            cur = conn.execute(
                "SELECT * FROM logical_elements WHERE id = ?;",
                (logical_element_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            created_at = _parse_db_datetime(row['created_at'])
            updated_at = _parse_db_datetime(row['updated_at'])
            return LogicalElement(
                id=row['id'],
                website_id=row['website_id'],
                element_key=row['element_key'],
                tag_name=row['tag_name'],
                role=row['role'],
                ax_name=row['ax_name'],
                route=row['route'] or '',
                component_context=row['component_context'],
                stable_attributes=json.loads(row['stable_attributes_json'] or '{}'),
                first_observed_state_id=row['first_observed_state_id'],
                created_at=created_at or datetime.now(timezone.utc),
                updated_at=updated_at or datetime.now(timezone.utc),
            )

    def list_logical_elements(
        self,
        website_id: str,
        route: str | None = None,
    ) -> list[LogicalElement]:
        """Lists logical elements scoped to a website, optionally filtered by canonical route (read-only)."""
        results = []
        with self.db_manager.connection() as conn:
            if route:
                clean_route = urlparse(route).path.rstrip('/') or '/' if '://' in route else route.split('?')[0].rstrip('/') or '/'
                cur = conn.execute(
                    "SELECT * FROM logical_elements WHERE website_id = ? AND route = ? ORDER BY created_at ASC;",
                    (website_id, clean_route),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM logical_elements WHERE website_id = ? ORDER BY created_at ASC;",
                    (website_id,),
                )
            for row in cur.fetchall():
                created_at = _parse_db_datetime(row['created_at'])
                updated_at = _parse_db_datetime(row['updated_at'])
                results.append(
                    LogicalElement(
                        id=row['id'],
                        website_id=row['website_id'],
                        element_key=row['element_key'],
                        tag_name=row['tag_name'],
                        role=row['role'],
                        ax_name=row['ax_name'],
                        route=row['route'] or '',
                        component_context=row['component_context'],
                        stable_attributes=json.loads(row['stable_attributes_json'] or '{}'),
                        first_observed_state_id=row['first_observed_state_id'],
                        created_at=created_at or datetime.now(timezone.utc),
                        updated_at=updated_at or datetime.now(timezone.utc),
                    )
                )
        return results

    def list_observations_for_logical_element(
        self,
        logical_element_id: str,
    ) -> list[ElementDescriptor]:
        """Lists all observed elements associated with a logical element (read-only)."""
        results = []
        with self.db_manager.connection() as conn:
            cur = conn.execute(
                "SELECT * FROM elements WHERE logical_element_id = ? ORDER BY observed_at DESC, id ASC;",
                (logical_element_id,),
            )
            for row in cur.fetchall():
                row_keys = row.keys()
                elem_kwargs = {
                    'id': row['id'],
                    'state_id': row['state_id'],
                    'tag_name': row['tag_name'],
                    'role': row['role'],
                    'ax_name': row['ax_name'],
                    'text_content': row['text_content'],
                    'selector_candidates': json.loads(row['selector_candidates_json'] or '[]'),
                    'attributes': json.loads(row['attributes_json'] or '{}'),
                    'is_interactive': bool(row['is_interactive']),
                    'bounding_box': json.loads(row['bounding_box_json']) if row['bounding_box_json'] else None,
                    'logical_element_id': row['logical_element_id'],
                }
                if 'is_visible' in row_keys and row['is_visible'] is not None:
                    elem_kwargs['is_visible'] = bool(row['is_visible'])
                else:
                    elem_kwargs['is_visible'] = None
                if 'is_enabled' in row_keys and row['is_enabled'] is not None:
                    elem_kwargs['is_enabled'] = bool(row['is_enabled'])
                else:
                    elem_kwargs['is_enabled'] = None
                if 'observed_at' in row_keys and row['observed_at']:
                    elem_kwargs['observed_at'] = _parse_db_datetime(row['observed_at'])
                results.append(ElementDescriptor(**elem_kwargs))
        return results

    def get_locator_candidates(
        self,
        *,
        observation_id: str | None = None,
        logical_element_id: str | None = None,
        website_id: str | None = None,
        status: LocatorValidationStatus | str | None = None,
    ) -> list[LocatorCandidate]:
        """Retrieves locator candidates matching given criteria (read-only)."""
        conditions = []
        params = []
        if observation_id:
            conditions.append("observation_id = ?")
            params.append(observation_id)
        if logical_element_id:
            conditions.append("logical_element_id = ?")
            params.append(logical_element_id)
        if website_id:
            conditions.append("website_id = ?")
            params.append(website_id)
        if status:
            status_val = status.value if isinstance(status, LocatorValidationStatus) else str(status)
            conditions.append("validation_status = ?")
            params.append(status_val)

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        query = f"SELECT * FROM locator_candidates {where_clause} ORDER BY confidence_score DESC, created_at ASC;"

        results = []
        with self.db_manager.connection() as conn:
            cur = conn.execute(query, tuple(params))
            for row in cur.fetchall():
                last_val_at = _parse_db_datetime(row['last_validated_at'])
                created_at = _parse_db_datetime(row['created_at'])
                results.append(
                    LocatorCandidate(
                        id=row['id'],
                        logical_element_id=row['logical_element_id'],
                        observation_id=row['observation_id'],
                        website_id=row['website_id'],
                        strategy=LocatorStrategy(row['strategy']),
                        value=row['value'],
                        playwright_snippet=row['playwright_snippet'],
                        validation_status=LocatorValidationStatus(row['validation_status']),
                        confidence_score=float(row['confidence_score'] or 0.0),
                        last_validated_at=last_val_at,
                        created_at=created_at or datetime.now(timezone.utc),
                    )
                )
        return results

    def record_locator_validation(
        self,
        validation: RuntimeValidationResult | LocatorValidation | dict[str, Any],
    ) -> LocatorValidation:
        """Records an append-only locator validation attempt and updates candidate status if approved.

        Hardened Validation Security Contract:
        1. Arbitrary dicts or unverified callers CANNOT promote a candidate to VALIDATED.
        2. Promotion to VALIDATED strictly requires:
           - A verified RuntimeValidationResult with a valid cryptographic validator token.
           - Matching website scope and intended element identity.
           - Exactly one matching element that resolves to the intended element.
           - Absence of failure_reason and presence of validation evidence.
        3. All validation attempts (including rejected/forged promotions) are persisted in locator_validations (append-only history).
        """
        from browser_use.knowledge.locator_validator import verify_validator_token

        now = datetime.now(timezone.utc)
        is_runtime_result = False
        token_valid = False
        website_id: str | None = None
        intended_element_id: str | None = None
        validator_token: str | None = None

        if isinstance(validation, RuntimeValidationResult):
            val_id = f"val_{uuid4()}"
            candidate_id = validation.candidate_id
            state_id = validation.state_id
            run_id = None
            status = validation.status
            matched_count = validation.matched_count
            resolved_element_id = validation.resolved_element_id
            execution_time_ms = validation.execution_time_ms
            evidence = dict(validation.evidence or {})
            failure_reason = validation.failure_reason
            tested_at = validation.tested_at or now
            is_runtime_result = True
            token_valid = verify_validator_token(validation, environment=getattr(self, 'environment', None))
            website_id = validation.website_id
            intended_element_id = validation.intended_element_id
            validator_token = validation.validator_token
            if validator_token:
                evidence['validator_token'] = validator_token
        elif isinstance(validation, LocatorValidation):
            val_id = validation.id
            candidate_id = validation.candidate_id
            state_id = validation.state_id
            run_id = validation.run_id
            status = validation.status
            matched_count = validation.matched_count
            resolved_element_id = validation.resolved_element_id
            execution_time_ms = validation.execution_time_ms
            evidence = dict(validation.evidence or {})
            failure_reason = validation.failure_reason
            tested_at = validation.tested_at or now
            validator_token = evidence.get('validator_token')
        elif isinstance(validation, dict):
            val_id = validation.get('id') or f"val_{uuid4()}"
            candidate_id = validation['candidate_id']
            state_id = validation['state_id']
            run_id = validation.get('run_id')
            raw_status = validation.get('status', 'untested')
            status = LocatorValidationStatus(raw_status) if isinstance(raw_status, str) else raw_status
            matched_count = validation.get('matched_count', 0)
            resolved_element_id = validation.get('resolved_element_id')
            execution_time_ms = float(validation.get('execution_time_ms', 0.0))
            evidence = dict(validation.get('evidence') or {})
            failure_reason = validation.get('failure_reason')
            tested_at = validation.get('tested_at') or now
            website_id = validation.get('website_id')
            intended_element_id = validation.get('intended_element_id')
            validator_token = validation.get('validator_token') or evidence.get('validator_token')
            if validator_token:
                evidence['validator_token'] = validator_token
        else:
            raise TypeError(f"Unsupported validation type: {type(validation)}")

        val_obj = LocatorValidation(
            id=val_id,
            candidate_id=candidate_id,
            state_id=state_id,
            run_id=run_id,
            status=status,
            matched_count=matched_count,
            resolved_element_id=resolved_element_id,
            execution_time_ms=execution_time_ms,
            evidence=evidence,
            failure_reason=failure_reason,
            tested_at=tested_at,
        )

        with self.db_manager.connection() as conn:
            # Check candidate exists
            cur = conn.execute(
                "SELECT id, logical_element_id, observation_id, website_id, validation_status FROM locator_candidates WHERE id = ?;",
                (candidate_id,),
            )
            cand_row = cur.fetchone()
            if not cand_row:
                raise ValueError(f"Locator candidate with ID '{candidate_id}' not found.")

            tested_time = tested_at if isinstance(tested_at, datetime) else now

            # Verify resolved_element_id foreign key constraint before insert
            resolved_elem_fk = resolved_element_id
            if resolved_elem_fk:
                cur = conn.execute("SELECT id FROM elements WHERE id = ?;", (resolved_elem_fk,))
                if not cur.fetchone():
                    resolved_elem_fk = None

            # Replay protection: check if validator token has already been consumed
            existing_token_record = None
            if validator_token:
                cur = conn.execute(
                    "SELECT id FROM locator_validations WHERE json_extract(evidence_json, '$.validator_token') = ?;",
                    (validator_token,),
                )
                existing_token_record = cur.fetchone()

            # Append-only insert into locator_validations
            conn.execute(
                """
                INSERT INTO locator_validations (
                    id, candidate_id, state_id, run_id, status, matched_count,
                    resolved_element_id, execution_time_ms, evidence_json,
                    failure_reason, tested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    val_id,
                    candidate_id,
                    state_id,
                    run_id,
                    status.value,
                    matched_count,
                    resolved_elem_fk,
                    execution_time_ms,
                    json.dumps(evidence),
                    failure_reason,
                    tested_time,
                ),
            )

            # Contract: Promotion to VALIDATED
            if status == LocatorValidationStatus.VALIDATED:
                rejection_reasons = []
                if existing_token_record:
                    rejection_reasons.append(
                        f"Validation token has already been consumed (replay detected, previously recorded in validation '{existing_token_record['id']}')"
                    )
                if not is_runtime_result or not token_valid:
                    rejection_reasons.append("Untrusted or unverified validation result (token invalid, expired, or missing)")
                if matched_count != 1:
                    rejection_reasons.append(f"Matched count is {matched_count}, strictly requires 1")
                if failure_reason:
                    rejection_reasons.append(f"Validation reported failure reason: {failure_reason}")
                if not evidence:
                    rejection_reasons.append("Validation evidence is empty")
                if website_id and cand_row['website_id'] and website_id != cand_row['website_id']:
                    rejection_reasons.append(f"Website scope mismatch: result '{website_id}' != candidate '{cand_row['website_id']}'")
                if intended_element_id and intended_element_id != cand_row['observation_id']:
                    rejection_reasons.append(f"Intended element mismatch: result '{intended_element_id}' != candidate '{cand_row['observation_id']}'")
                if resolved_element_id != cand_row['observation_id']:
                    rejection_reasons.append(f"Resolved element mismatch: resolved '{resolved_element_id}' != intended '{cand_row['observation_id']}'")

                if not rejection_reasons:
                    conn.execute(
                        """
                        UPDATE locator_candidates
                        SET validation_status = ?, last_validated_at = ?
                        WHERE id = ?;
                        """,
                        (LocatorValidationStatus.VALIDATED.value, now, candidate_id),
                    )
                else:
                    logger.warning(
                        f"[WebsiteKnowledgeStore] Refused promotion to VALIDATED for candidate '{candidate_id}': "
                        + "; ".join(rejection_reasons)
                    )
            elif status in (
                LocatorValidationStatus.FAILED,
                LocatorValidationStatus.AMBIGUOUS,
                LocatorValidationStatus.STALE,
            ):
                conn.execute(
                    """
                    UPDATE locator_candidates
                    SET validation_status = ?, last_validated_at = ?
                    WHERE id = ?;
                    """,
                    (status.value, now, candidate_id),
                )

            conn.commit()

        return val_obj

    def get_locator_validation_history(
        self,
        candidate_id: str,
    ) -> list[LocatorValidation]:
        """Retrieves append-only validation history for a locator candidate (read-only)."""
        results = []
        with self.db_manager.connection() as conn:
            cur = conn.execute(
                "SELECT * FROM locator_validations WHERE candidate_id = ? ORDER BY tested_at DESC;",
                (candidate_id,),
            )
            for row in cur.fetchall():
                tested_at = _parse_db_datetime(row['tested_at'])
                results.append(
                    LocatorValidation(
                        id=row['id'],
                        candidate_id=row['candidate_id'],
                        state_id=row['state_id'],
                        run_id=row['run_id'],
                        status=LocatorValidationStatus(row['status']),
                        matched_count=int(row['matched_count'] or 0),
                        resolved_element_id=row['resolved_element_id'],
                        execution_time_ms=float(row['execution_time_ms'] or 0.0),
                        evidence=json.loads(row['evidence_json'] or '{}'),
                        failure_reason=row['failure_reason'],
                        tested_at=tested_at or datetime.now(timezone.utc),
                    )
                )
        return results

    # ==========================================
    # 3. Action Transitions
    # ==========================================
    def record_action_transition(
        self,
        source_state_id: str,
        action_type: str,
        action_params: dict[str, Any],
        target_state_id: str | None = None,
        target_element_id: str | None = None,
        is_success: bool = True,
        error_message: str | None = None,
        preconditions: dict[str, Any] | None = None,
        expected_outcome: str | None = None,
        tab_id: str | None = None,
        target_tab_id: str | None = None,
        validation_status: ValidationStatus | str | None = None,
        precondition_status: str = 'unverified',
        allow_cross_origin: bool = False,
        target_metadata: dict[str, Any] | None = None,
        logical_element_id: str | None = None,
        locator_candidate_id: str | None = None,
    ) -> ActionTransition:
        """Record an observed state transition resulting from an action."""
        # Resolve target_metadata and logical_element_id from target_element_id if not explicitly provided
        if target_element_id:
            try:
                with self.db_manager.connection() as conn:
                    cur = conn.execute("SELECT * FROM elements WHERE id = ?;", (target_element_id,))
                    el_row = cur.fetchone()
                    if el_row:
                        cols = el_row.keys() if hasattr(el_row, 'keys') else []
                        if not target_metadata:
                            attrs = {}
                            try:
                                attrs = json.loads(el_row['attributes_json'] or '{}')
                            except Exception:
                                pass
                            target_metadata = {
                                'tag_name': el_row['tag_name'],
                                'role': el_row['role'],
                                'ax_name': el_row['ax_name'],
                                'attributes': attrs,
                            }
                        if not logical_element_id and 'logical_element_id' in cols and el_row['logical_element_id']:
                            logical_element_id = el_row['logical_element_id']
            except Exception:
                pass

        # Collect raw secret values from action_params before sanitization
        from browser_use.knowledge.snapshot import (
            is_target_sensitive,
            sanitize_action_params,
            sanitize_dict_data,
            sanitize_text_value,
        )
        raw_secret_values = set()
        if is_target_sensitive(target_metadata) and isinstance(action_params, dict):
            for k in ('text', 'value', 'content', 'input', 'string_value'):
                val = action_params.get(k)
                if isinstance(val, str) and val.strip():
                    raw_secret_values.add(val)

        # Sanitize action_params and context before persistence
        action_params = sanitize_action_params(action_params, target_metadata=target_metadata)
        params_json = json.dumps(action_params or {}, sort_keys=True)
        if error_message:
            error_message = sanitize_text_value(error_message)
            for sval in raw_secret_values:
                error_message = error_message.replace(sval, '[REDACTED]')
        if expected_outcome:
            expected_outcome = sanitize_text_value(expected_outcome)
            for sval in raw_secret_values:
                expected_outcome = expected_outcome.replace(sval, '[REDACTED]')

        if hasattr(preconditions, 'model_dump'):
            precond_dict = preconditions.model_dump(mode='json')
        elif isinstance(preconditions, dict):
            precond_dict = dict(preconditions)
        else:
            precond_dict = {}
        precond_dict = sanitize_dict_data(precond_dict, target_metadata=target_metadata)
        precond_str = json.dumps(precond_dict, sort_keys=True, default=str)
        for sval in raw_secret_values:
            precond_str = precond_str.replace(sval, '[REDACTED]')
        precond_json = precond_str
        now = datetime.now(timezone.utc)

        with self.db_manager.connection() as conn:
            # Check schema version / columns for action_transitions
            cur = conn.execute("PRAGMA table_info(action_transitions);")
            at_cols = {r[1] for r in cur.fetchall()}
            has_logical_cols = 'logical_element_id' in at_cols

            # Cross-origin boundary validation: prevent silent cross-website graph contamination
            if target_state_id:
                src_site = conn.execute("SELECT website_id FROM page_states WHERE id = ?;", (source_state_id,)).fetchone()
                tgt_site = conn.execute("SELECT website_id FROM page_states WHERE id = ?;", (target_state_id,)).fetchone()
                if src_site and tgt_site and src_site['website_id'] != tgt_site['website_id']:
                    if not allow_cross_origin:
                        logger.warning(
                            f"[WebsiteKnowledgeStore] Blocked unauthorized cross-website transition: "
                            f"source {source_state_id} (website {src_site['website_id']}) -> "
                            f"target {target_state_id} (website {tgt_site['website_id']}). "
                            f"Quarantining target_state_id."
                        )
                        target_state_id = None
                        if validation_status is None or validation_status == ValidationStatus.VALIDATED:
                            validation_status = ValidationStatus.UNCERTAIN
                        error_message = (
                            f"UNAUTHORIZED_CROSS_ORIGIN: Transition from website {src_site['website_id']} "
                            f"to external website {tgt_site['website_id']} is not authorized."
                        )

            # Check if transition already exists between same source, action, and target
            cur = conn.execute(
                """
                SELECT * FROM action_transitions
                WHERE source_state_id = ? AND action_type = ?
                AND (target_state_id = ? OR (target_state_id IS NULL AND ? IS NULL));
                """,
                (source_state_id, action_type, target_state_id, target_state_id),
            )
            without_index = {k: v for k, v in json.loads(params_json).items() if k != 'index'}
            existing = next((
                row for row in cur.fetchall()
                if row['action_params_json'] == params_json or (
                    logical_element_id and has_logical_cols and row['logical_element_id'] == logical_element_id
                    and {k: v for k, v in json.loads(row['action_params_json']).items() if k != 'index'} == without_index
                )
            ), None)

            if existing:
                trans_id = existing['id']
                if validation_status is not None:
                    new_status = validation_status.value if isinstance(validation_status, ValidationStatus) else str(validation_status)
                else:
                    new_status = ValidationStatus.VALIDATED.value if is_success else ValidationStatus.FAILED.value

                # Prevent contradictory status where validation_status is 'failed' but success_count increments
                is_effective_success = is_success and (new_status != ValidationStatus.FAILED.value)

                if has_logical_cols:
                    conn.execute(
                        """
                        UPDATE action_transitions
                        SET success_count = success_count + ?,
                            failure_count = failure_count + ?,
                            validation_status = ?,
                            last_error = ?,
                            last_tested_at = ?,
                            target_element_id = COALESCE(?, target_element_id),
                            logical_element_id = COALESCE(?, logical_element_id),
                            locator_candidate_id = COALESCE(?, locator_candidate_id),
                            tab_id = COALESCE(?, tab_id),
                            target_tab_id = COALESCE(?, target_tab_id),
                            preconditions_json = CASE WHEN ? != '{}' THEN ? ELSE preconditions_json END,
                            precondition_status = COALESCE(?, precondition_status)
                        WHERE id = ?;
                        """,
                        (
                            1 if is_effective_success else 0,
                            0 if is_effective_success else 1,
                            new_status,
                            error_message if not is_effective_success else existing['last_error'],
                            now,
                            target_element_id,
                            logical_element_id,
                            locator_candidate_id,
                            tab_id,
                            target_tab_id,
                            precond_json,
                            precond_json,
                            precondition_status,
                            trans_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE action_transitions
                        SET success_count = success_count + ?,
                            failure_count = failure_count + ?,
                            validation_status = ?,
                            last_error = ?,
                            last_tested_at = ?,
                            target_element_id = COALESCE(?, target_element_id),
                            tab_id = COALESCE(?, tab_id),
                            target_tab_id = COALESCE(?, target_tab_id),
                            preconditions_json = CASE WHEN ? != '{}' THEN ? ELSE preconditions_json END,
                            precondition_status = COALESCE(?, precondition_status)
                        WHERE id = ?;
                        """,
                        (
                            1 if is_effective_success else 0,
                            0 if is_effective_success else 1,
                            new_status,
                            error_message if not is_effective_success else existing['last_error'],
                            now,
                            target_element_id,
                            tab_id,
                            target_tab_id,
                            precond_json,
                            precond_json,
                            precondition_status,
                            trans_id,
                        ),
                    )
                conn.commit()

                cols = existing.keys() if hasattr(existing, 'keys') else []
                return ActionTransition(
                    id=trans_id,
                    source_state_id=existing['source_state_id'],
                    target_state_id=existing['target_state_id'],
                    action_type=existing['action_type'],
                    action_params=json.loads(existing['action_params_json']),
                    target_element_id=target_element_id or existing['target_element_id'],
                    logical_element_id=logical_element_id or (existing['logical_element_id'] if 'logical_element_id' in cols else None),
                    locator_candidate_id=locator_candidate_id or (existing['locator_candidate_id'] if 'locator_candidate_id' in cols else None),
                    tab_id=tab_id or (existing['tab_id'] if 'tab_id' in cols else None),
                    target_tab_id=target_tab_id or (existing['target_tab_id'] if 'target_tab_id' in cols else None),
                    validation_status=ValidationStatus(new_status),
                    success_count=existing['success_count'] + (1 if is_effective_success else 0),
                    failure_count=existing['failure_count'] + (0 if is_effective_success else 1),
                    last_error=error_message if not is_effective_success else existing['last_error'],
                    preconditions=precond_dict if precond_dict else json.loads(existing['preconditions_json']),
                    precondition_status=precondition_status or (existing['precondition_status'] if 'precondition_status' in cols else 'unverified'),
                    expected_outcome=existing['expected_outcome'],
                    created_at=existing['created_at'],
                    last_tested_at=now,
                )

            # Insert new transition
            trans_id = str(uuid4())
            if validation_status is not None:
                val_status = validation_status.value if isinstance(validation_status, ValidationStatus) else str(validation_status)
            else:
                val_status = ValidationStatus.VALIDATED.value if is_success else ValidationStatus.FAILED.value

            is_effective_success = is_success and (val_status != ValidationStatus.FAILED.value)
            if has_logical_cols:
                conn.execute(
                    """
                    INSERT INTO action_transitions (
                        id, source_state_id, target_state_id, action_type, action_params_json,
                        target_element_id, logical_element_id, locator_candidate_id,
                        tab_id, target_tab_id, validation_status, success_count, failure_count,
                        last_error, preconditions_json, precondition_status, expected_outcome, created_at, last_tested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        trans_id,
                        source_state_id,
                        target_state_id,
                        action_type,
                        params_json,
                        target_element_id,
                        logical_element_id,
                        locator_candidate_id,
                        tab_id,
                        target_tab_id,
                        val_status,
                        1 if is_effective_success else 0,
                        0 if is_effective_success else 1,
                        error_message,
                        precond_json,
                        precondition_status,
                        expected_outcome,
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO action_transitions (
                        id, source_state_id, target_state_id, action_type, action_params_json,
                        target_element_id, tab_id, target_tab_id, validation_status, success_count, failure_count,
                        last_error, preconditions_json, precondition_status, expected_outcome, created_at, last_tested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        trans_id,
                        source_state_id,
                        target_state_id,
                        action_type,
                        params_json,
                        target_element_id,
                        tab_id,
                        target_tab_id,
                        val_status,
                        1 if is_effective_success else 0,
                        0 if is_effective_success else 1,
                        error_message,
                        precond_json,
                        precondition_status,
                        expected_outcome,
                        now,
                        now,
                    ),
                )
            conn.commit()

        return ActionTransition(
            id=trans_id,
            source_state_id=source_state_id,
            target_state_id=target_state_id,
            action_type=action_type,
            action_params=action_params or {},
            target_element_id=target_element_id,
            logical_element_id=logical_element_id,
            locator_candidate_id=locator_candidate_id,
            tab_id=tab_id,
            target_tab_id=target_tab_id,
            validation_status=ValidationStatus(val_status),
            success_count=1 if is_effective_success else 0,
            failure_count=0 if is_effective_success else 1,
            last_error=error_message,
            preconditions=json.loads(precond_json),
            precondition_status=precondition_status,
            expected_outcome=expected_outcome,
            created_at=now,
            last_tested_at=now,
        )

    def _row_to_transition(self, row: Any) -> ActionTransition:
        """Convert a database row to an ActionTransition model."""
        cols = row.keys() if hasattr(row, 'keys') else []
        return ActionTransition(
            id=row['id'],
            source_state_id=row['source_state_id'],
            target_state_id=row['target_state_id'],
            action_type=row['action_type'],
            action_params=json.loads(row['action_params_json'] or '{}'),
            target_element_id=row['target_element_id'],
            logical_element_id=row['logical_element_id'] if 'logical_element_id' in cols else None,
            locator_candidate_id=row['locator_candidate_id'] if 'locator_candidate_id' in cols else None,
            tab_id=row['tab_id'] if 'tab_id' in cols else None,
            target_tab_id=row['target_tab_id'] if 'target_tab_id' in cols else None,
            validation_status=ValidationStatus(row['validation_status']),
            success_count=row['success_count'],
            failure_count=row['failure_count'],
            last_error=row['last_error'],
            preconditions=json.loads(row['preconditions_json'] or '{}'),
            precondition_status=row['precondition_status'] if 'precondition_status' in cols else 'unverified',
            expected_outcome=row['expected_outcome'],
            created_at=row['created_at'],
            last_tested_at=row['last_tested_at'],
        )

    def get_transitions_from_state(self, source_state_id: str) -> list[ActionTransition]:
        """Fetch all action transitions originating from a page state."""
        transitions = []
        with self.db_manager.connection() as conn:
            cur = conn.execute("SELECT * FROM action_transitions WHERE source_state_id = ?;", (source_state_id,))
            for row in cur.fetchall():
                transitions.append(self._row_to_transition(row))
        return transitions

    # ==========================================
    # 4. Exploration Runs
    # ==========================================
    def start_exploration_run(self, website_id: str, task: str) -> ExplorationRun:
        """Create and track a new exploration run."""
        from browser_use.knowledge.snapshot import sanitize_text_value
        clean_task = sanitize_text_value(task)
        run_id = str(uuid4())
        now = datetime.now(timezone.utc)
        with self.db_manager.connection() as conn:
            conn.execute(
                """
                INSERT INTO exploration_runs (id, website_id, task, start_time, status)
                VALUES (?, ?, ?, ?, 'running');
                """,
                (run_id, website_id, clean_task, now),
            )
            conn.commit()

        return ExplorationRun(
            id=run_id,
            website_id=website_id,
            task=clean_task,
            start_time=now,
            status='running',
        )

    def finish_exploration_run(
        self,
        run_id: str,
        discovered_states: int,
        reused_transitions: int,
        failed_actions: int,
        status: str = 'completed',
        total_action_attempts: int = 0,
        blocked_actions: int = 0,
        browser_execution_failures: int = 0,
        unverified_actions: int = 0,
        observed_state_changes: int = 0,
        verified_outcomes: int = 0,
        contradicted_outcomes: int = 0,
        inconclusive_validations: int = 0,
        deferred_actions: int = 0,
    ) -> None:
        """Mark an exploration run complete with comprehensive execution and outcome metrics."""
        now = datetime.now(timezone.utc)
        with self.db_manager.connection() as conn:
            cur = conn.execute("PRAGMA table_info(exploration_runs);")
            cols = {row['name'] for row in cur.fetchall()}
            if 'total_action_attempts' in cols:
                conn.execute(
                    """
                    UPDATE exploration_runs
                    SET end_time = ?, discovered_states_count = ?, reused_transitions_count = ?,
                        failed_actions_count = ?, status = ?,
                        total_action_attempts = ?, blocked_actions_count = ?,
                        browser_execution_failures_count = ?, unverified_actions_count = ?,
                        observed_state_changes_count = ?, verified_outcomes_count = ?,
                        contradicted_outcomes_count = ?, inconclusive_validations_count = ?,
                        deferred_actions_count = ?
                    WHERE id = ?;
                    """,
                    (
                        now, discovered_states, reused_transitions, failed_actions, status,
                        total_action_attempts, blocked_actions, browser_execution_failures,
                        unverified_actions, observed_state_changes, verified_outcomes,
                        contradicted_outcomes, inconclusive_validations, deferred_actions,
                        run_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE exploration_runs
                    SET end_time = ?, discovered_states_count = ?, reused_transitions_count = ?,
                        failed_actions_count = ?, status = ?
                    WHERE id = ?;
                    """,
                    (now, discovered_states, reused_transitions, failed_actions, status, run_id),
                )
            conn.commit()

    # ==========================================
    # 5. Validation Attempts History
    # ==========================================
    def record_validation_attempt(
        self,
        result: Any,
        transition_id: str | None = None,
    ) -> str:
        """Persist a fine-grained outcome validation record and evidence references."""
        from browser_use.exploration.views import ValidationOutcome

        val_id = str(uuid4())
        trans_id = transition_id or getattr(result, 'attempt_id', None) or val_id
        from browser_use.knowledge.snapshot import sanitize_dict_data, sanitize_text_value
        raw_evidence = getattr(result, 'evidence_references', {}) or {}
        sanitized_evidence = sanitize_dict_data(raw_evidence) if isinstance(raw_evidence, dict) else raw_evidence
        evidence_json = json.dumps(sanitized_evidence, sort_keys=True)
        outcome_val = getattr(result, 'outcome', ValidationOutcome.EXECUTED_UNVERIFIED)
        outcome_str = outcome_val.value if hasattr(outcome_val, 'value') else str(outcome_val)
        is_success = (outcome_val == ValidationOutcome.OUTCOME_SUPPORTED)
        err_msg = getattr(result, 'browser_error', None)
        if err_msg:
            err_msg = sanitize_text_value(err_msg)
        rationale = getattr(result, 'validation_rationale', '')
        if rationale:
            rationale = sanitize_text_value(rationale)

        with self.db_manager.connection() as conn:
            # Foreign key check: transition_id must exist in action_transitions
            row = conn.execute("SELECT id FROM action_transitions WHERE id = ?;", (trans_id,)).fetchone()
            if not row:
                logger.debug(f"Transition {trans_id} not present in database; skipping validation_attempt record.")
                return val_id

            conn.execute(
                """
                INSERT INTO validation_attempts (
                    id, transition_id, run_id, tested_at, success,
                    observed_state_id, error_message, outcome, rule_name,
                    evidence_json, rationale, attempt_id, action_type,
                    source_state_id, target_state_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    val_id,
                    trans_id,
                    getattr(result, 'run_id', None),
                    getattr(result, 'validated_at', datetime.now(timezone.utc)),
                    1 if is_success else 0,
                    getattr(result, 'target_state_id', None),
                    err_msg,
                    outcome_str,
                    getattr(result, 'rule_name', None),
                    evidence_json,
                    rationale,
                    getattr(result, 'attempt_id', val_id),
                    getattr(result, 'action_type', 'unknown'),
                    getattr(result, 'source_state_id', ''),
                    getattr(result, 'target_state_id', None),
                ),
            )
            conn.commit()
        return val_id

    def get_validation_attempts(
        self,
        transition_id: str | None = None,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve validation attempts by transition_id or run_id."""
        query = "SELECT * FROM validation_attempts"
        params: list[Any] = []
        conditions: list[str] = []
        if transition_id:
            conditions.append("transition_id = ?")
            params.append(transition_id)
        if run_id:
            conditions.append("run_id = ?")
            params.append(run_id)

        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY tested_at ASC;"

        records = []
        with self.db_manager.connection() as conn:
            cur = conn.execute(query, params)
            for r in cur.fetchall():
                row_dict = dict(r)
                if "evidence_json" in row_dict and row_dict["evidence_json"]:
                    try:
                        row_dict["evidence"] = json.loads(row_dict["evidence_json"])
                    except Exception:
                        row_dict["evidence"] = {}
                records.append(row_dict)
        return records

    # ==========================================
    # 6. Read-Only Observation Dataset Export
    # ==========================================
    def export_observation_dataset(self, website_id_or_domain: str | None = None) -> ObservationDataset:
        """
        Exports a complete, structured observation dataset for downstream QA analysis agents
        (functional, accessibility, visual, security, performance) without requiring a browser session.
        """
        with self.db_manager.connection() as conn:
            # 1. Identify Website
            if website_id_or_domain:
                cur = conn.execute(
                    "SELECT * FROM websites WHERE id = ? OR domain = ? OR origin = ?;",
                    (website_id_or_domain, website_id_or_domain, website_id_or_domain),
                )
            else:
                cur = conn.execute("SELECT * FROM websites ORDER BY updated_at DESC LIMIT 1;")
            site_row = cur.fetchone()
            if not site_row:
                raise ValueError(f"No website record found for '{website_id_or_domain or 'default'}'")

            website = WebsiteIdentity(
                id=site_row['id'],
                domain=site_row['domain'],
                origin=site_row['origin'],
                environment=site_row['environment'],
                created_at=site_row['created_at'],
                updated_at=site_row['updated_at'],
            )

            # 2. Page States
            cur = conn.execute("SELECT * FROM page_states WHERE website_id = ? ORDER BY visit_count DESC;", (website.id,))
            page_states = []
            for r in cur.fetchall():
                row_cols = r.keys() if hasattr(r, 'keys') else []
                page_states.append(
                    PageState(
                        id=r['id'],
                        website_id=r['website_id'],
                        url_route=r['url_route'],
                        url_full=r['url_full'],
                        title=r['title'],
                        structural_hash=r['structural_hash'],
                        content_hash=r['content_hash'],
                        snapshot_path=r['snapshot_path'],
                        created_at=r['created_at'],
                        last_seen_at=r['last_seen_at'],
                        visit_count=r['visit_count'],
                        canonical_id=r['canonical_id'] if 'canonical_id' in row_cols else None,
                        canonical_fingerprint=r['canonical_fingerprint'] if 'canonical_fingerprint' in row_cols else None,
                        ui_context_json=r['ui_context_json'] if 'ui_context_json' in row_cols else None,
                    )
                )

            # 3. Elements
            elements = []
            for ps in page_states:
                elements.extend(self.get_elements_for_state(ps.id))

            # 4. Transitions
            state_ids = [ps.id for ps in page_states]
            state_id_set = set(state_ids)
            transitions = []
            if state_ids:
                placeholders = ','.join('?' for _ in state_ids)
                cur = conn.execute(f"SELECT * FROM action_transitions WHERE source_state_id IN ({placeholders});", state_ids)
                for tr in cur.fetchall():
                    transition_obj = self._row_to_transition(tr)
                    if transition_obj.target_state_id and transition_obj.target_state_id not in state_id_set:
                        logger.warning(
                            f"Export quarantine: transition {transition_obj.id} has target_state_id "
                            f"{transition_obj.target_state_id} outside exported website {website.domain}. "
                            f"Quarantining target_state_id as None in dataset export."
                        )
                        transition_obj.target_state_id = None
                    transitions.append(transition_obj)

            # 5. Exploration Runs
            cur = conn.execute("SELECT * FROM exploration_runs WHERE website_id = ? ORDER BY start_time DESC;", (website.id,))
            runs = []
            for r in cur.fetchall():
                runs.append(
                    ExplorationRun(
                        id=r['id'],
                        website_id=r['website_id'],
                        task=r['task'],
                        start_time=r['start_time'],
                        end_time=r['end_time'],
                        discovered_states_count=r['discovered_states_count'],
                        reused_transitions_count=r['reused_transitions_count'],
                        failed_actions_count=r['failed_actions_count'],
                        status=r['status'],
                    )
                )

            # 6. Snapshots
            snapshots = {}
            for ps in page_states:
                if ps.snapshot_path:
                    snap = self.snapshot_storage.load_snapshot(ps.snapshot_path)
                    if snap:
                        snapshots[ps.id] = snap

            summary = {
                'website_domain': website.domain,
                'total_states': len(page_states),
                'total_elements': len(elements),
                'total_transitions': len(transitions),
                'total_snapshots': len(snapshots),
                'total_runs': len(runs),
            }

            return ObservationDataset(
                schema_version='2.0',
                exported_at=datetime.now(timezone.utc),
                website=website,
                runs=runs,
                page_states=page_states,
                elements=elements,
                transitions=transitions,
                snapshots=snapshots,
                summary=summary,
            )

    def export_observation_dataset_json(
        self,
        website_id_or_domain: str | None = None,
        file_path: Path | str | None = None,
        indent: int = 2,
    ) -> str:
        """Exports observation dataset as formatted JSON string and optionally saves to disk."""
        dataset = self.export_observation_dataset(website_id_or_domain)
        json_str = dataset.model_dump_json(indent=indent)
        if file_path:
            p = Path(file_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, 'w', encoding='utf-8') as f:
                f.write(json_str)
        return json_str

    # ==========================================
    # 6. Downstream Query Interfaces (Stage 2B Step 4)
    # ==========================================
    def get_ranked_locators(
        self,
        website_id: str,
        target_state_id: str | None = None,
        target_route: str | None = None,
        observation_id: str | None = None,
        logical_element_id: str | None = None,
    ) -> list[RankedLocatorCandidate]:
        """Retrieves and ranks locator candidates for an element or context with validation provenance."""
        if not website_id:
            raise ValueError("website_id is required to enforce website boundary isolation.")

        cands = self.get_locator_candidates(
            observation_id=observation_id,
            logical_element_id=logical_element_id,
            website_id=website_id,
        )
        if not cands:
            return []

        cand_ids = [c.id for c in cands]
        validations_by_cand: dict[str, list[LocatorValidation]] = {}
        with self.db_manager.connection() as conn:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='locator_validations';")
            if cur.fetchone():
                pl = ','.join('?' for _ in cand_ids)
                val_rows = conn.execute(
                    f"SELECT * FROM locator_validations WHERE candidate_id IN ({pl}) ORDER BY tested_at DESC;",
                    tuple(cand_ids),
                ).fetchall()
                for vr in val_rows:
                    validations_by_cand.setdefault(vr['candidate_id'], []).append(
                        LocatorValidation(
                            id=vr['id'],
                            candidate_id=vr['candidate_id'],
                            state_id=vr['state_id'],
                            run_id=vr['run_id'],
                            status=LocatorValidationStatus(vr['status']),
                            matched_count=vr['matched_count'],
                            resolved_element_id=vr['resolved_element_id'],
                            execution_time_ms=float(vr['execution_time_ms'] or 0.0),
                            evidence=json.loads(vr['evidence_json'] or '{}'),
                            failure_reason=vr['failure_reason'],
                            tested_at=_parse_db_datetime(vr['tested_at']) or datetime.now(timezone.utc),
                        )
                    )

            st_rows = conn.execute("SELECT id, url_route FROM page_states WHERE website_id = ?;", (website_id,)).fetchall()
            state_routes = {r['id']: (r['url_route'] or '') for r in st_rows}

        from browser_use.knowledge.query import LocatorRanker
        return LocatorRanker.rank_candidates(
            candidates=cands,
            target_state_id=target_state_id,
            target_route=target_route,
            validations_by_cand=validations_by_cand,
            state_routes=state_routes,
        )

    def get_automation_transitions(
        self,
        website_id: str,
        run_id: str | None = None,
        route: str | None = None,
        limit: int = 100,
    ) -> list[AutomationTransitionView]:
        """Exposes structured, read-only retrieval of action transitions for test-development agents."""
        return self.automation_query.get_transitions(
            website_id=website_id,
            run_id=run_id,
            route=route,
            limit=limit,
        )

    def get_manual_testing_catalog(
        self,
        website_id: str,
        route: str | None = None,
    ) -> ManualTestingCatalogView:
        """Exposes catalogued logical elements and observed interactions for manual testing agents."""
        return self.manual_testing_query.get_catalog(
            website_id=website_id,
            route=route,
        )

    def get_reliability_report(
        self,
        website_id: str,
    ) -> WebsiteReliabilityReport:
        """Exposes read-only accessibility gaps, locator health, and metadata completeness for analyzer agents."""
        return self.analyzer_query.get_reliability_report(website_id=website_id)

    # ==========================================
    # 7. Controlled Downstream Agent Consumers (Stage 2B Step 5)
    # ==========================================
    def get_automation_consumer(self) -> Any:
        """Returns the read-only automation test-development consumer adapter."""
        return self.automation_consumer

    def get_manual_testing_consumer(self) -> Any:
        """Returns the read-only manual testing consumer adapter."""
        return self.manual_testing_consumer

    def get_analyzer_consumer(self) -> Any:
        """Returns the read-only website analyzer consumer adapter."""
        return self.analyzer_consumer

    # ==========================================
    # 8. Downstream Agent Entry Points (Stage 2B Step 6)
    # ==========================================
    def get_automation_agent(self, website_id: str, run_id: str | None = None) -> Any:
        """Returns the read-only automation test-development agent entry point."""
        from browser_use.agents.automation.agent import AutomationTestDevelopmentAgent
        return AutomationTestDevelopmentAgent(website_id=website_id, store=self, run_id=run_id)

    def get_manual_testing_agent(self, website_id: str) -> Any:
        """Returns the read-only manual testing agent entry point."""
        from browser_use.agents.manual.agent import ManualTestingAgent
        return ManualTestingAgent(website_id=website_id, store=self)

    def get_website_analyzer_agent(self, website_id: str) -> Any:
        """Returns the read-only website analyzer agent entry point."""
        from browser_use.agents.analyzer.agent import WebsiteAnalyzerAgent
        return WebsiteAnalyzerAgent(website_id=website_id, store=self)

    # ==========================================
    # 9. Test Compilations & Execution Attempts (Stage 8B.1)
    # ==========================================
    def record_test_compilation(self, record: TestCompilationRecord) -> TestCompilationRecord:
        """Stores a static Playwright TypeScript compilation record."""
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO test_compilations (
                    id, specification_id, website_id, workflow_run_id,
                    compiler_version, artifact_path, content_hash, status,
                    is_generated, is_reviewed, is_approved, is_executable,
                    has_been_executed, requires_human_approval, is_archived,
                    diagnostics_json, provenance_json, created_at, reviewed_at,
                    approved_at, archived_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.compilation_id,
                    record.specification_id,
                    record.website_id,
                    record.workflow_run_id,
                    record.compiler_version,
                    record.artifact_path,
                    record.content_hash,
                    record.status.value if hasattr(record.status, "value") else str(record.status),
                    1 if record.is_generated else 0,
                    1 if record.is_reviewed else 0,
                    1 if record.is_approved else 0,
                    0,  # is_executable is permanently 0
                    1 if record.has_been_executed else 0,
                    1 if record.requires_human_approval else 0,
                    1 if record.is_archived else 0,
                    json.dumps(record.diagnostics),
                    json.dumps(record.provenance),
                    record.created_at,
                    record.reviewed_at,
                    record.approved_at,
                    record.archived_at,
                ),
            )
            conn.commit()
        return record

    def get_test_compilation(self, compilation_id: str) -> TestCompilationRecord | None:
        """Retrieves a compilation record by compilation_id."""
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM test_compilations WHERE id = ?", (compilation_id,)).fetchone()
            if not row:
                return None
            return self._row_to_test_compilation(row)

    def list_test_compilations(
        self,
        website_id: str | None = None,
        specification_id: str | None = None,
    ) -> list[TestCompilationRecord]:
        """Lists test compilations, optionally filtered by website_id or specification_id."""
        query = "SELECT * FROM test_compilations WHERE 1=1"
        params: list[Any] = []
        if website_id:
            query += " AND website_id = ?"
            params.append(website_id)
        if specification_id:
            query += " AND specification_id = ?"
            params.append(specification_id)
        query += " ORDER BY created_at DESC"
        with self.db.connection() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
            return [self._row_to_test_compilation(r) for r in rows]

    def _row_to_test_compilation(self, row: sqlite3.Row) -> TestCompilationRecord:
        keys = row.keys() if hasattr(row, "keys") else []
        return TestCompilationRecord(
            compilation_id=row["id"],
            specification_id=row["specification_id"],
            website_id=row["website_id"],
            workflow_run_id=row["workflow_run_id"],
            compiler_version=row["compiler_version"],
            artifact_path=row["artifact_path"],
            content_hash=row["content_hash"],
            status=CompilationStatus(row["status"]),
            is_generated=bool(row["is_generated"]),
            is_reviewed=bool(row["is_reviewed"]),
            is_approved=bool(row["is_approved"]),
            is_executable=False,
            has_been_executed=bool(row["has_been_executed"]),
            requires_human_approval=bool(row["requires_human_approval"]),
            is_archived=bool(row["is_archived"]) if "is_archived" in keys else False,
            diagnostics=json.loads(row["diagnostics_json"] or "[]"),
            provenance=json.loads(row["provenance_json"] or "{}"),
            created_at=_parse_db_datetime(row["created_at"]) or datetime.now(timezone.utc),
            reviewed_at=_parse_db_datetime(row["reviewed_at"]),
            approved_at=_parse_db_datetime(row["approved_at"]),
            archived_at=_parse_db_datetime(row["archived_at"]) if "archived_at" in keys else None,
        )

    def archive_test_compilation(self, compilation_id: str) -> TestCompilationRecord:
        """Soft-archives a test compilation to prevent future execution while preserving audit history."""
        comp = self.get_test_compilation(compilation_id)
        if not comp:
            raise ValueError(f"Test compilation with id '{compilation_id}' not found.")
        now = datetime.now(timezone.utc)
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE test_compilations SET is_archived = 1, archived_at = ? WHERE id = ?",
                (now, compilation_id),
            )
            conn.commit()
        updated = self.get_test_compilation(compilation_id)
        assert updated is not None
        return updated

    def approve_test_compilation(self, compilation_id: str, approved_by: str | None = None) -> TestCompilationRecord:
        """Approves a compiled test specification for execution after verifying artifact content integrity.

        Verifies that the compiled artifact file on disk (if artifact_path is set) matches the recorded content_hash.
        Updates is_approved=True, approved_at=now, and is_reviewed=True.
        Preserves invariant: is_executable remains False permanently.
        """
        comp = self.get_test_compilation(compilation_id)
        if not comp:
            raise ValueError(f"Test compilation with id '{compilation_id}' not found.")

        if comp.is_archived:
            raise ValueError(f"Cannot approve archived compilation '{compilation_id}'.")

        if comp.artifact_path:
            artifact_file = Path(comp.artifact_path)
            if artifact_file.exists():
                import hashlib
                file_hash = hashlib.sha256(artifact_file.read_bytes()).hexdigest()
                if file_hash != comp.content_hash:
                    raise ValueError(
                        f"Cannot approve compilation '{compilation_id}': artifact content hash on disk ({file_hash}) "
                        f"does not match recorded compilation hash ({comp.content_hash})."
                    )

        now = datetime.now(timezone.utc)
        prov = dict(comp.provenance)
        if approved_by:
            prov["approved_by"] = approved_by

        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE test_compilations
                SET is_approved = 1,
                    approved_at = ?,
                    is_reviewed = 1,
                    reviewed_at = COALESCE(reviewed_at, ?),
                    provenance_json = ?
                WHERE id = ?
                """,
                (now, now, json.dumps(prov), compilation_id),
            )
            conn.commit()

        updated = self.get_test_compilation(compilation_id)
        assert updated is not None
        return updated

    def record_execution_attempt(self, record: ExecutionAttemptRecord) -> ExecutionAttemptRecord:
        """Stores a test execution attempt record with strict approval and consistency enforcement."""
        comp = self.get_test_compilation(record.compilation_id)
        if not comp:
            raise ValueError(
                f"Cannot record execution attempt: Test compilation with id '{record.compilation_id}' does not exist."
            )

        if comp.is_archived:
            raise ValueError(
                f"Cannot record execution attempt: Test compilation '{record.compilation_id}' has been archived."
            )

        if comp.specification_id != record.specification_id:
            raise ValueError(
                f"Specification ID mismatch: attempt specifies '{record.specification_id}', "
                f"but compilation belongs to '{comp.specification_id}'."
            )
        if comp.website_id != record.website_id:
            raise ValueError(
                f"Website ID mismatch: attempt specifies '{record.website_id}', "
                f"but compilation belongs to '{comp.website_id}'."
            )

        # Contextual approval enforcement
        if comp.requires_human_approval and not comp.is_approved:
            if record.lifecycle_status == ExecutionLifecycleStatus.IN_PROGRESS:
                raise ValueError(
                    f"Cannot start execution attempt in IN_PROGRESS: Test compilation '{comp.compilation_id}' "
                    "requires human approval before execution."
                )
            if record.lifecycle_status == ExecutionLifecycleStatus.APPROVED:
                raise ValueError(
                    f"Cannot record execution attempt as APPROVED: Test compilation '{comp.compilation_id}' "
                    "has not been granted human approval."
                )
            if record.lifecycle_status == ExecutionLifecycleStatus.PENDING:
                # Safely defer to AWAITING_APPROVAL
                record = record.model_copy(update={"lifecycle_status": ExecutionLifecycleStatus.AWAITING_APPROVAL})

        # Artifact integrity verification if compilation was approved and has artifact file
        if comp.is_approved and comp.artifact_path:
            art_file = Path(comp.artifact_path)
            if art_file.exists():
                import hashlib
                file_hash = hashlib.sha256(art_file.read_bytes()).hexdigest()
                if file_hash != comp.content_hash:
                    raise ValueError(
                        f"Approval invalidated: Artifact content hash on disk ({file_hash}) "
                        f"does not match recorded compilation hash ({comp.content_hash})."
                    )

        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO execution_attempts (
                    id, compilation_id, specification_id, website_id,
                    environment, attempt_number, correlation_id, lifecycle_status,
                    failure_classification, failure_details_json, started_at,
                    ended_at, duration_ms, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.attempt_id,
                    record.compilation_id,
                    record.specification_id,
                    record.website_id,
                    record.environment,
                    record.attempt_number,
                    record.correlation_id,
                    record.lifecycle_status.value if hasattr(record.lifecycle_status, "value") else str(record.lifecycle_status),
                    record.failure_classification.value if hasattr(record.failure_classification, "value") else str(record.failure_classification),
                    json.dumps(record.failure_details),
                    record.started_at,
                    record.ended_at,
                    record.duration_ms,
                    record.created_at,
                    record.updated_at,
                ),
            )
            conn.commit()
        return record

    def update_execution_attempt_status(
        self,
        attempt_id: str,
        new_status: ExecutionLifecycleStatus,
        failure_classification: FailureClassification = FailureClassification.NONE,
        failure_details: dict[str, Any] | None = None,
        ended_at: datetime | None = None,
        duration_ms: float | None = None,
    ) -> ExecutionAttemptRecord:
        """Updates the lifecycle status of an execution attempt, verifying legal transitions atomically."""
        now = datetime.now(timezone.utc)
        effective_ended = ended_at
        if new_status in (
            ExecutionLifecycleStatus.PASSED,
            ExecutionLifecycleStatus.FAILED,
            ExecutionLifecycleStatus.BLOCKED,
            ExecutionLifecycleStatus.CANCELLED,
            ExecutionLifecycleStatus.INTERRUPTED,
        ) and not effective_ended:
            effective_ended = now

        # Atomic transaction with Compare-And-Swap (CAS)
        with self.db.connection() as conn:
            old_iso = conn.isolation_level
            conn.isolation_level = None
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute("SELECT * FROM execution_attempts WHERE id = ?", (attempt_id,)).fetchone()
                if not row:
                    raise ValueError(f"Execution attempt with id '{attempt_id}' not found.")

                current_status = ExecutionLifecycleStatus(row["lifecycle_status"])
                compilation_id = row["compilation_id"]

                # 1. State machine transition legality check
                if not can_transition_execution_state(current_status, new_status):
                    raise ValueError(
                        f"Illegal execution lifecycle transition: cannot transition from '{current_status.value}' to '{new_status.value}'."
                    )

                # 2. Contextual approval check when entering APPROVED or IN_PROGRESS
                if new_status in (ExecutionLifecycleStatus.APPROVED, ExecutionLifecycleStatus.IN_PROGRESS):
                    comp_row = conn.execute("SELECT * FROM test_compilations WHERE id = ?", (compilation_id,)).fetchone()
                    if comp_row:
                        requires_approval = bool(comp_row["requires_human_approval"])
                        is_approved = bool(comp_row["is_approved"])
                        is_archived = bool(comp_row["is_archived"]) if "is_archived" in comp_row.keys() else False

                        if is_archived:
                            raise ValueError(f"Cannot execute attempt: Test compilation '{compilation_id}' has been archived.")

                        if requires_approval and not is_approved:
                            raise ValueError(
                                f"Cannot transition to {new_status.value.upper()}: Test compilation '{compilation_id}' "
                                "requires human approval before execution."
                            )

                        # Verify artifact content hash if file exists
                        artifact_path = comp_row["artifact_path"]
                        if artifact_path:
                            art_file = Path(artifact_path)
                            if art_file.exists():
                                import hashlib
                                file_hash = hashlib.sha256(art_file.read_bytes()).hexdigest()
                                if file_hash != comp_row["content_hash"]:
                                    raise ValueError(
                                        f"Cannot transition to {new_status.value.upper()}: Approval invalidated by artifact content hash mismatch for compilation '{compilation_id}'."
                                    )

                eff_details = failure_details if failure_details is not None else json.loads(row["failure_details_json"] or "{}")

                # 3. Atomic CAS update conditioned on expected previous status
                cur = conn.execute(
                    """
                    UPDATE execution_attempts
                    SET lifecycle_status = ?,
                        failure_classification = ?,
                        failure_details_json = ?,
                        ended_at = COALESCE(?, ended_at),
                        duration_ms = COALESCE(?, duration_ms),
                        updated_at = ?
                    WHERE id = ? AND lifecycle_status = ?
                    """,
                    (
                        new_status.value,
                        failure_classification.value,
                        json.dumps(eff_details),
                        effective_ended,
                        duration_ms,
                        now,
                        attempt_id,
                        current_status.value,
                    ),
                )
                if cur.rowcount == 0:
                    raise RuntimeError(
                        f"Concurrent status modification detected for execution attempt '{attempt_id}'. "
                        f"Expected status was '{current_status.value}', but database record was modified concurrently."
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.isolation_level = old_iso

        updated = self.get_execution_attempt(attempt_id)
        assert updated is not None
        return updated
        return updated

    def get_execution_attempt(self, attempt_id: str) -> ExecutionAttemptRecord | None:
        """Retrieves an execution attempt by attempt_id."""
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM execution_attempts WHERE id = ?", (attempt_id,)).fetchone()
            if not row:
                return None
            return self._row_to_execution_attempt(row)

    def list_execution_attempts(
        self,
        compilation_id: str | None = None,
        specification_id: str | None = None,
    ) -> list[ExecutionAttemptRecord]:
        """Lists execution attempts, optionally filtered by compilation_id or specification_id."""
        query = "SELECT * FROM execution_attempts WHERE 1=1"
        params: list[Any] = []
        if compilation_id:
            query += " AND compilation_id = ?"
            params.append(compilation_id)
        if specification_id:
            query += " AND specification_id = ?"
            params.append(specification_id)
        query += " ORDER BY attempt_number ASC, created_at DESC"
        with self.db.connection() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
            return [self._row_to_execution_attempt(r) for r in rows]

    def _row_to_execution_attempt(self, row: sqlite3.Row) -> ExecutionAttemptRecord:
        return ExecutionAttemptRecord(
            attempt_id=row["id"],
            compilation_id=row["compilation_id"],
            specification_id=row["specification_id"],
            website_id=row["website_id"],
            environment=row["environment"],
            attempt_number=row["attempt_number"],
            correlation_id=row["correlation_id"],
            lifecycle_status=ExecutionLifecycleStatus(row["lifecycle_status"]),
            failure_classification=FailureClassification(row["failure_classification"]),
            failure_details=json.loads(row["failure_details_json"] or "{}"),
            started_at=_parse_db_datetime(row["started_at"]),
            ended_at=_parse_db_datetime(row["ended_at"]),
            duration_ms=float(row["duration_ms"] or 0.0),
            created_at=_parse_db_datetime(row["created_at"]) or datetime.now(timezone.utc),
            updated_at=_parse_db_datetime(row["updated_at"]) or datetime.now(timezone.utc),
        )

    def record_precondition_evaluation(
        self,
        record: ReplayPreconditionEvaluationRecord,
    ) -> ReplayPreconditionEvaluationRecord:
        """Stores a step precondition evaluation record."""
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO replay_precondition_evaluations (
                    id, execution_attempt_id, step_number, transition_id,
                    expected_canonical_id, observed_canonical_id,
                    expected_url_or_route, observed_url_or_route,
                    locator_candidate_id, locator_strategy, locator_value,
                    evaluation_status, is_satisfied, failure_reason_code,
                    failure_rationale, validation_provenance_json, evaluated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.evaluation_id,
                    record.execution_attempt_id,
                    record.step_number,
                    record.transition_id,
                    record.expected_canonical_id,
                    record.observed_canonical_id,
                    record.expected_url_or_route,
                    record.observed_url_or_route,
                    record.locator_candidate_id,
                    record.locator_strategy,
                    record.locator_value,
                    record.evaluation_status.value if hasattr(record.evaluation_status, "value") else str(record.evaluation_status),
                    1 if record.is_satisfied else 0,
                    record.failure_reason_code,
                    record.failure_rationale,
                    json.dumps(record.validation_provenance),
                    record.evaluated_at,
                ),
            )
            conn.commit()
        return record

    def get_precondition_evaluations(
        self,
        execution_attempt_id: str,
    ) -> list[ReplayPreconditionEvaluationRecord]:
        """Retrieves all precondition evaluations for an execution attempt ordered by step_number."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM replay_precondition_evaluations WHERE execution_attempt_id = ? ORDER BY step_number ASC",
                (execution_attempt_id,),
            ).fetchall()
            return [self._row_to_precondition_evaluation(r) for r in rows]

    def _row_to_precondition_evaluation(self, row: sqlite3.Row) -> ReplayPreconditionEvaluationRecord:
        return ReplayPreconditionEvaluationRecord(
            evaluation_id=row["id"],
            execution_attempt_id=row["execution_attempt_id"],
            step_number=row["step_number"],
            transition_id=row["transition_id"],
            expected_canonical_id=row["expected_canonical_id"],
            observed_canonical_id=row["observed_canonical_id"],
            expected_url_or_route=row["expected_url_or_route"],
            observed_url_or_route=row["observed_url_or_route"],
            locator_candidate_id=row["locator_candidate_id"],
            locator_strategy=row["locator_strategy"],
            locator_value=row["locator_value"],
            evaluation_status=PreconditionEvaluationStatus(row["evaluation_status"]),
            is_satisfied=bool(row["is_satisfied"]),
            failure_reason_code=row["failure_reason_code"],
            failure_rationale=row["failure_rationale"],
            validation_provenance=json.loads(row["validation_provenance_json"] or "{}"),
            evaluated_at=_parse_db_datetime(row["evaluated_at"]) or datetime.now(timezone.utc),
        )

    def record_outcome_verification(
        self,
        record: OutcomeVerificationRecord,
    ) -> OutcomeVerificationRecord:
        """Stores a post-action outcome verification record."""
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO outcome_verification_records (
                    id, execution_attempt_id, step_number, transition_id,
                    action_type, action_attempted, action_succeeded,
                    outcome_verified, verification_status, expected_outcome,
                    observed_outcome, verification_method, evidence_reference,
                    evidence_payload_json, failure_reason, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.verification_id,
                    record.execution_attempt_id,
                    record.step_number,
                    record.transition_id,
                    record.action_type,
                    1 if record.action_attempted else 0,
                    1 if record.action_succeeded else 0,
                    1 if record.outcome_verified else 0,
                    record.verification_status.value if hasattr(record.verification_status, "value") else str(record.verification_status),
                    record.expected_outcome,
                    record.observed_outcome,
                    record.verification_method.value if hasattr(record.verification_method, "value") else str(record.verification_method),
                    record.evidence_reference,
                    json.dumps(record.evidence_payload),
                    record.failure_reason,
                    record.verified_at,
                ),
            )
            conn.commit()
        return record

    def get_outcome_verifications(
        self,
        execution_attempt_id: str,
    ) -> list[OutcomeVerificationRecord]:
        """Retrieves all outcome verification records for an execution attempt ordered by step_number."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM outcome_verification_records WHERE execution_attempt_id = ? ORDER BY step_number ASC",
                (execution_attempt_id,),
            ).fetchall()
            return [self._row_to_outcome_verification(r) for r in rows]

    def _row_to_outcome_verification(self, row: sqlite3.Row) -> OutcomeVerificationRecord:
        return OutcomeVerificationRecord(
            verification_id=row["id"],
            execution_attempt_id=row["execution_attempt_id"],
            step_number=row["step_number"],
            transition_id=row["transition_id"],
            action_type=row["action_type"],
            action_attempted=bool(row["action_attempted"]),
            action_succeeded=bool(row["action_succeeded"]),
            outcome_verified=bool(row["outcome_verified"]),
            verification_status=OutcomeVerificationStatus(row["verification_status"]),
            expected_outcome=row["expected_outcome"],
            observed_outcome=row["observed_outcome"],
            verification_method=VerificationMethod(row["verification_method"]),
            evidence_reference=row["evidence_reference"],
            evidence_payload=json.loads(row["evidence_payload_json"] or "{}"),
            failure_reason=row["failure_reason"],
            verified_at=_parse_db_datetime(row["verified_at"]) or datetime.now(timezone.utc),
        )

    def recover_interrupted_attempts(self, website_id: str | None = None) -> int:
        """
        Sweeps execution_attempts to recover any attempts orphaned in IN_PROGRESS status
        due to host crashes, process termination, or unhandled errors.

        Transitions status to INTERRUPTED with failure_classification = SYSTEM_INTERRUPTED.
        Returns the count of recovered attempts.
        """
        query = "UPDATE execution_attempts SET lifecycle_status = ?, failure_classification = ?, ended_at = ?, updated_at = ? WHERE lifecycle_status = ?"
        now = datetime.now(timezone.utc)
        params = [
            ExecutionLifecycleStatus.INTERRUPTED.value,
            FailureClassification.SYSTEM_INTERRUPTED.value,
            now,
            now,
            ExecutionLifecycleStatus.IN_PROGRESS.value,
        ]
        if website_id:
            query += " AND website_id = ?"
            params.append(website_id)

        with self.db.connection() as conn:
            cur = conn.execute(query, tuple(params))
            conn.commit()
            return cur.rowcount




