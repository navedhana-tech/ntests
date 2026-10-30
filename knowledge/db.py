from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

logger = logging.getLogger(__name__)

CURRENT_SCHEMA_VERSION = 3
STAGE8B_SCHEMA_VERSION = 3

PROD_DB_PATH = (Path(__file__).resolve().parent.parent / 'data' / 'knowledge' / 'knowledge.db').resolve()

SCHEMA_V1 = """
-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Websites & Environments
CREATE TABLE IF NOT EXISTS websites (
    id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    origin TEXT NOT NULL,
    environment TEXT NOT NULL DEFAULT 'production',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(origin, environment)
);

-- Page States (unique states within website)
CREATE TABLE IF NOT EXISTS page_states (
    id TEXT PRIMARY KEY,
    website_id TEXT NOT NULL,
    url_route TEXT NOT NULL,
    url_full TEXT NOT NULL,
    title TEXT DEFAULT '',
    structural_hash TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    snapshot_path TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    visit_count INTEGER DEFAULT 1,
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE,
    UNIQUE(website_id, structural_hash)
);

CREATE INDEX IF NOT EXISTS idx_states_site_route ON page_states(website_id, url_route);
CREATE INDEX IF NOT EXISTS idx_states_struct_hash ON page_states(structural_hash);

-- Normalized Interactive Elements
CREATE TABLE IF NOT EXISTS elements (
    id TEXT PRIMARY KEY,
    state_id TEXT NOT NULL,
    tag_name TEXT NOT NULL,
    role TEXT,
    ax_name TEXT,
    text_content TEXT,
    selector_candidates_json TEXT NOT NULL DEFAULT '[]',
    attributes_json TEXT NOT NULL DEFAULT '{}',
    is_interactive BOOLEAN DEFAULT 1,
    bounding_box_json TEXT,
    FOREIGN KEY (state_id) REFERENCES page_states(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_elements_state ON elements(state_id);
CREATE INDEX IF NOT EXISTS idx_elements_role_name ON elements(role, ax_name);

-- Actions and Transitions
CREATE TABLE IF NOT EXISTS action_transitions (
    id TEXT PRIMARY KEY,
    source_state_id TEXT NOT NULL,
    target_state_id TEXT,
    action_type TEXT NOT NULL,
    action_params_json TEXT NOT NULL DEFAULT '{}',
    target_element_id TEXT,
    tab_id TEXT,
    target_tab_id TEXT,
    validation_status TEXT NOT NULL DEFAULT 'validated',
    success_count INTEGER DEFAULT 1,
    failure_count INTEGER DEFAULT 0,
    last_error TEXT,
    preconditions_json TEXT NOT NULL DEFAULT '{}',
    expected_outcome TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_tested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (source_state_id) REFERENCES page_states(id) ON DELETE CASCADE,
    FOREIGN KEY (target_state_id) REFERENCES page_states(id) ON DELETE SET NULL,
    FOREIGN KEY (target_element_id) REFERENCES elements(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_transitions_src ON action_transitions(source_state_id);
CREATE INDEX IF NOT EXISTS idx_transitions_target ON action_transitions(target_state_id);
CREATE INDEX IF NOT EXISTS idx_transitions_action ON action_transitions(source_state_id, action_type);

-- Exploration Runs
CREATE TABLE IF NOT EXISTS exploration_runs (
    id TEXT PRIMARY KEY,
    website_id TEXT NOT NULL,
    task TEXT NOT NULL,
    start_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    end_time TIMESTAMP,
    discovered_states_count INTEGER DEFAULT 0,
    reused_transitions_count INTEGER DEFAULT 0,
    failed_actions_count INTEGER DEFAULT 0,
    status TEXT DEFAULT 'running',
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE
);

-- Validation History
CREATE TABLE IF NOT EXISTS validation_attempts (
    id TEXT PRIMARY KEY,
    transition_id TEXT NOT NULL,
    run_id TEXT,
    tested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    success BOOLEAN NOT NULL,
    observed_state_id TEXT,
    error_message TEXT,
    FOREIGN KEY (transition_id) REFERENCES action_transitions(id) ON DELETE CASCADE,
    FOREIGN KEY (run_id) REFERENCES exploration_runs(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_validation_trans ON validation_attempts(transition_id);
"""


class DatabaseManager:
    """Manages SQLite connections, pragmas, and versioned schema migrations."""

    def __init__(
        self,
        db_path: str | Path,
        allow_prod_migration: bool = False,
        auto_migrate: bool = True,
        target_version: int = CURRENT_SCHEMA_VERSION,
    ):
        self.db_path = Path(db_path).resolve()
        self.allow_prod_migration = allow_prod_migration
        self.auto_migrate = auto_migrate
        self.target_version = target_version
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_database()

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager yielding a properly configured connection and ensuring close."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES,
        )
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode = WAL;')
        conn.execute('PRAGMA foreign_keys = ON;')
        conn.execute('PRAGMA synchronous = NORMAL;')
        conn.execute('PRAGMA busy_timeout = 5000;')
        try:
            yield conn
        finally:
            conn.close()

    def init_database(self) -> None:
        """Applies schema migrations up to CURRENT_SCHEMA_VERSION."""
        with self.connection() as conn:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version';")
            if not cur.fetchone():
                logger.info(f"Initializing knowledge database at {self.db_path}")
                conn.executescript(SCHEMA_V1)
                conn.execute("INSERT INTO schema_version (version) VALUES (1);")
                conn.commit()

            # Ensure Phase 4-6 legacy columns exist on older v1 databases
            self._ensure_phase4_6_columns(conn)

            # Check version and apply migration v2 if needed
            cur = conn.execute("SELECT MAX(version) FROM schema_version;")
            row = cur.fetchone()
            current_version = row[0] if row and row[0] is not None else 0

            if current_version > self.target_version:
                logger.warning(
                    f"Database at {self.db_path} has schema version {current_version}, which is newer than supported target version {self.target_version}."
                )

            if current_version < self.target_version:
                if not self.auto_migrate:
                    logger.info(f"Database at {self.db_path} kept at v{current_version} (auto_migrate=False)")
                    return

                # Production boundary protection: do not auto-migrate production DB
                if self.db_path == PROD_DB_PATH and not self.allow_prod_migration and not os.environ.get('ALLOW_PROD_MIGRATION'):
                    logger.warning(
                        f"Active production database at {self.db_path} is at version {current_version}. "
                        f"Automatic migration to v{self.target_version} is prevented to protect production boundary. "
                        "Execute migration through a controlled migration run."
                    )
                    return

                if current_version < 2 and self.target_version >= 2:
                    logger.info(f"Migrating knowledge database from v{current_version} to v2 (Stage 2B Stable Element Identity)")
                    apply_migration_v2(conn)
                    current_version = 2
                if current_version < 3 and self.target_version >= 3:
                    logger.info(f"Migrating knowledge database from v{current_version} to v3 (Stage 8B.1 Persistence Contracts)")
                    apply_migration_v3(conn)
                    current_version = 3

    @staticmethod
    def _ensure_phase4_6_columns(conn: sqlite3.Connection) -> None:
        """Ensures legacy columns added in Phases 4, 5, and 6 exist on v1 tables."""
        # Ensure multi-tab columns exist on action_transitions
        cur = conn.execute("PRAGMA table_info(action_transitions);")
        cols = {row['name'] for row in cur.fetchall()}
        if 'tab_id' not in cols:
            conn.execute("ALTER TABLE action_transitions ADD COLUMN tab_id TEXT;")
        if 'target_tab_id' not in cols:
            conn.execute("ALTER TABLE action_transitions ADD COLUMN target_tab_id TEXT;")

        # Phase 5: Ensure outcome validation columns exist on validation_attempts
        cur = conn.execute("PRAGMA table_info(validation_attempts);")
        val_cols = {row['name'] for row in cur.fetchall()}
        if 'outcome' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN outcome TEXT;")
        if 'rule_name' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN rule_name TEXT;")
        if 'evidence_json' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN evidence_json TEXT DEFAULT '{}';")
        if 'rationale' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN rationale TEXT;")
        if 'attempt_id' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN attempt_id TEXT;")
        if 'action_type' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN action_type TEXT;")
        if 'source_state_id' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN source_state_id TEXT;")
        if 'target_state_id' not in val_cols:
            conn.execute("ALTER TABLE validation_attempts ADD COLUMN target_state_id TEXT;")

        # Phase 5: Ensure outcome metric counters exist on exploration_runs
        cur = conn.execute("PRAGMA table_info(exploration_runs);")
        run_cols = {row['name'] for row in cur.fetchall()}
        if 'total_action_attempts' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN total_action_attempts INTEGER DEFAULT 0;")
        if 'blocked_actions_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN blocked_actions_count INTEGER DEFAULT 0;")
        if 'browser_execution_failures_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN browser_execution_failures_count INTEGER DEFAULT 0;")
        if 'unverified_actions_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN unverified_actions_count INTEGER DEFAULT 0;")
        if 'observed_state_changes_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN observed_state_changes_count INTEGER DEFAULT 0;")
        if 'verified_outcomes_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN verified_outcomes_count INTEGER DEFAULT 0;")
        if 'contradicted_outcomes_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN contradicted_outcomes_count INTEGER DEFAULT 0;")
        if 'inconclusive_validations_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN inconclusive_validations_count INTEGER DEFAULT 0;")
        if 'deferred_actions_count' not in run_cols:
            conn.execute("ALTER TABLE exploration_runs ADD COLUMN deferred_actions_count INTEGER DEFAULT 0;")

        # Phase 6: Ensure canonical state identity columns exist on page_states
        cur = conn.execute("PRAGMA table_info(page_states);")
        state_cols = {row['name'] for row in cur.fetchall()}
        if 'canonical_id' not in state_cols:
            conn.execute("ALTER TABLE page_states ADD COLUMN canonical_id TEXT;")
        if 'canonical_fingerprint' not in state_cols:
            conn.execute("ALTER TABLE page_states ADD COLUMN canonical_fingerprint TEXT;")
        if 'ui_context_json' not in state_cols:
            conn.execute("ALTER TABLE page_states ADD COLUMN ui_context_json TEXT DEFAULT '{}';")

        # Phase 6: Ensure precondition status exists on action_transitions
        cur = conn.execute("PRAGMA table_info(action_transitions);")
        trans_cols = {row['name'] for row in cur.fetchall()}
        if 'precondition_status' not in trans_cols:
            conn.execute("ALTER TABLE action_transitions ADD COLUMN precondition_status TEXT DEFAULT 'unverified';")

        conn.execute("CREATE INDEX IF NOT EXISTS idx_validation_run ON validation_attempts(run_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_validation_outcome ON validation_attempts(outcome);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_states_canonical ON page_states(website_id, canonical_id);")
        conn.commit()

    def apply_migration_v2(self, conn: sqlite3.Connection | None = None) -> None:
        """Applies Migration v2 to the database."""
        if conn is not None:
            apply_migration_v2(conn)
        else:
            with self.connection() as c:
                apply_migration_v2(c)

    def apply_migration_v3(self, conn: sqlite3.Connection | None = None) -> None:
        """Applies Migration v3 (Stage 8B.1 Persistence Contracts) to the database."""
        if conn is not None:
            apply_migration_v3(conn)
        else:
            with self.connection() as c:
                apply_migration_v3(c)

    def rollback_migration_v3(self, conn: sqlite3.Connection | None = None, force: bool = False) -> None:
        """Rolls back Migration v3 from the database."""
        if conn is not None:
            rollback_migration_v3(conn, force=force)
        else:
            with self.connection() as c:
                rollback_migration_v3(c, force=force)


def apply_migration_v2(conn: sqlite3.Connection) -> None:
    """Applies Migration v2 (Stage 2B Stable Element Identity and Locator Registry).

    Creates:
    - logical_elements table and indexes (without UNIQUE(website_id, element_key))
    - locator_candidates table and indexes
    - locator_validations table and indexes
    Alters:
    - elements table: adds logical_element_id, is_visible, is_enabled, observed_at
    Updates:
    - schema_version table to version 2

    Executed atomically inside an immediate transaction with rollback on error.
    """
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    row = cur.fetchone()
    current_version = row[0] if row and row[0] is not None else 0
    if current_version >= 2:
        logger.info(f"Database already at version {current_version}; skipping migration v2.")
        return

    old_iso = conn.isolation_level
    # Disable Python sqlite3 autocommit/implicit commit for manual transaction control
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE;")

        # 1. Create logical_elements table
        # NOTE: element_key is intentionally NOT unique per website to avoid accidental
        # merges when structural context is weak or ambiguous.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS logical_elements (
                id TEXT PRIMARY KEY,
                website_id TEXT NOT NULL,
                element_key TEXT NOT NULL,
                tag_name TEXT NOT NULL,
                role TEXT,
                ax_name TEXT,
                route TEXT,
                component_context TEXT,
                stable_attributes_json TEXT NOT NULL DEFAULT '{}',
                first_observed_state_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE,
                FOREIGN KEY (first_observed_state_id) REFERENCES page_states(id) ON DELETE SET NULL
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_logical_elements_site_key ON logical_elements(website_id, element_key);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_logical_elements_site_role_name ON logical_elements(website_id, role, ax_name);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_logical_elements_site_route ON logical_elements(website_id, route);")

        # 2. Alter elements table with Stage 2B observation extensions
        cur = conn.execute("PRAGMA table_info(elements);")
        elem_cols = {r['name'] if hasattr(r, 'keys') else r[1] for r in cur.fetchall()}
        if "logical_element_id" not in elem_cols:
            conn.execute("ALTER TABLE elements ADD COLUMN logical_element_id TEXT REFERENCES logical_elements(id) ON DELETE SET NULL;")
        if "is_visible" not in elem_cols:
            conn.execute("ALTER TABLE elements ADD COLUMN is_visible BOOLEAN DEFAULT NULL;")
        if "is_enabled" not in elem_cols:
            conn.execute("ALTER TABLE elements ADD COLUMN is_enabled BOOLEAN DEFAULT NULL;")
        if "observed_at" not in elem_cols:
            # Nullable timestamp without non-constant default for SQLite ALTER TABLE compatibility
            conn.execute("ALTER TABLE elements ADD COLUMN observed_at TIMESTAMP;")

        conn.execute("CREATE INDEX IF NOT EXISTS idx_elements_logical_id ON elements(logical_element_id);")

        # 3. Create locator_candidates table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS locator_candidates (
                id TEXT PRIMARY KEY,
                logical_element_id TEXT,
                observation_id TEXT NOT NULL,
                website_id TEXT NOT NULL,
                strategy TEXT NOT NULL,
                value TEXT NOT NULL,
                playwright_snippet TEXT,
                validation_status TEXT NOT NULL DEFAULT 'not_tested',
                confidence_score REAL DEFAULT 0.0,
                last_validated_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (logical_element_id) REFERENCES logical_elements(id) ON DELETE SET NULL,
                FOREIGN KEY (observation_id) REFERENCES elements(id) ON DELETE CASCADE,
                FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_locator_candidates_logical ON locator_candidates(logical_element_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_locator_candidates_observation ON locator_candidates(observation_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_locator_candidates_site_status ON locator_candidates(website_id, validation_status);")

        # 4. Create locator_validations table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS locator_validations (
                id TEXT PRIMARY KEY,
                candidate_id TEXT NOT NULL,
                state_id TEXT,
                run_id TEXT,
                status TEXT NOT NULL,
                matched_count INTEGER NOT NULL DEFAULT 0,
                resolved_element_id TEXT,
                execution_time_ms REAL DEFAULT 0.0,
                evidence_json TEXT NOT NULL DEFAULT '{}',
                failure_reason TEXT,
                tested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (candidate_id) REFERENCES locator_candidates(id) ON DELETE CASCADE,
                FOREIGN KEY (state_id) REFERENCES page_states(id) ON DELETE SET NULL,
                FOREIGN KEY (run_id) REFERENCES exploration_runs(id) ON DELETE SET NULL,
                FOREIGN KEY (resolved_element_id) REFERENCES elements(id) ON DELETE SET NULL
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_locator_validations_candidate ON locator_validations(candidate_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_locator_validations_state ON locator_validations(state_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_locator_validations_run ON locator_validations(run_id);")

        # 5. Alter action_transitions with logical_element_id and locator_candidate_id
        cur = conn.execute("PRAGMA table_info(action_transitions);")
        trans_cols = {r['name'] if hasattr(r, 'keys') else r[1] for r in cur.fetchall()}
        if "logical_element_id" not in trans_cols:
            conn.execute("ALTER TABLE action_transitions ADD COLUMN logical_element_id TEXT REFERENCES logical_elements(id) ON DELETE SET NULL;")
        if "locator_candidate_id" not in trans_cols:
            conn.execute("ALTER TABLE action_transitions ADD COLUMN locator_candidate_id TEXT REFERENCES locator_candidates(id) ON DELETE SET NULL;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_transitions_logical ON action_transitions(logical_element_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_transitions_locator ON action_transitions(locator_candidate_id);")

        # 6. Record version 2
        conn.execute("INSERT INTO schema_version (version) VALUES (2);")

        conn.execute("COMMIT;")
        logger.info("Migration v2 successfully applied.")
    except Exception as exc:
        conn.execute("ROLLBACK;")
        logger.error(f"Migration v2 failed and was rolled back: {exc}")
        raise
    finally:
        conn.isolation_level = old_iso


def apply_migration_v3(conn: sqlite3.Connection) -> None:
    """Applies Migration v3 (Stage 8B.1 Persistence Contracts).

    Creates:
    - test_compilations table and indexes
    - execution_attempts table and indexes
    - replay_precondition_evaluations table and indexes
    - outcome_verification_records table and indexes
    Updates:
    - schema_version table to version 3

    Executed atomically inside an immediate transaction with rollback on error.
    """
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    row = cur.fetchone()
    current_version = row[0] if row and row[0] is not None else 0
    if current_version >= 3:
        logger.info(f"Database already at version {current_version}; skipping migration v3.")
        return

    old_iso = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE;")

        # 1. Create test_compilations table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS test_compilations (
                id TEXT PRIMARY KEY,
                specification_id TEXT NOT NULL,
                website_id TEXT NOT NULL,
                workflow_run_id TEXT,
                compiler_version TEXT NOT NULL,
                artifact_path TEXT,
                content_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                is_generated BOOLEAN NOT NULL DEFAULT 1,
                is_reviewed BOOLEAN NOT NULL DEFAULT 0,
                is_approved BOOLEAN NOT NULL DEFAULT 0,
                is_executable BOOLEAN NOT NULL DEFAULT 0,
                has_been_executed BOOLEAN NOT NULL DEFAULT 0,
                requires_human_approval BOOLEAN NOT NULL DEFAULT 0,
                is_archived BOOLEAN NOT NULL DEFAULT 0,
                diagnostics_json TEXT NOT NULL DEFAULT '[]',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TIMESTAMP,
                approved_at TIMESTAMP,
                archived_at TIMESTAMP,
                FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE RESTRICT,
                FOREIGN KEY (workflow_run_id) REFERENCES exploration_runs(id) ON DELETE SET NULL
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_compilations_spec ON test_compilations(specification_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_compilations_site_status ON test_compilations(website_id, status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_compilations_hash ON test_compilations(content_hash);")

        # 2. Create execution_attempts table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS execution_attempts (
                id TEXT PRIMARY KEY,
                compilation_id TEXT NOT NULL,
                specification_id TEXT NOT NULL,
                website_id TEXT NOT NULL,
                environment TEXT NOT NULL DEFAULT 'production',
                attempt_number INTEGER NOT NULL DEFAULT 1,
                correlation_id TEXT NOT NULL,
                lifecycle_status TEXT NOT NULL,
                failure_classification TEXT NOT NULL DEFAULT 'none',
                failure_details_json TEXT NOT NULL DEFAULT '{}',
                started_at TIMESTAMP,
                ended_at TIMESTAMP,
                duration_ms REAL DEFAULT 0.0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (compilation_id) REFERENCES test_compilations(id) ON DELETE RESTRICT,
                FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE RESTRICT,
                UNIQUE(compilation_id, attempt_number)
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_attempts_compilation ON execution_attempts(compilation_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_attempts_spec_status ON execution_attempts(specification_id, lifecycle_status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_attempts_correlation ON execution_attempts(correlation_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_attempts_site_env ON execution_attempts(website_id, environment);")

        # 3. Create replay_precondition_evaluations table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS replay_precondition_evaluations (
                id TEXT PRIMARY KEY,
                execution_attempt_id TEXT NOT NULL,
                step_number INTEGER NOT NULL,
                transition_id TEXT,
                expected_canonical_id TEXT,
                observed_canonical_id TEXT,
                expected_url_or_route TEXT,
                observed_url_or_route TEXT,
                locator_candidate_id TEXT,
                locator_strategy TEXT,
                locator_value TEXT,
                evaluation_status TEXT NOT NULL,
                is_satisfied BOOLEAN NOT NULL DEFAULT 0,
                failure_reason_code TEXT,
                failure_rationale TEXT,
                validation_provenance_json TEXT NOT NULL DEFAULT '{}',
                evaluated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (execution_attempt_id) REFERENCES execution_attempts(id) ON DELETE RESTRICT,
                FOREIGN KEY (transition_id) REFERENCES action_transitions(id) ON DELETE SET NULL,
                FOREIGN KEY (locator_candidate_id) REFERENCES locator_candidates(id) ON DELETE SET NULL,
                UNIQUE(execution_attempt_id, step_number)
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_preconditions_attempt ON replay_precondition_evaluations(execution_attempt_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_preconditions_trans ON replay_precondition_evaluations(transition_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_preconditions_status ON replay_precondition_evaluations(evaluation_status);")

        # 4. Create outcome_verification_records table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS outcome_verification_records (
                id TEXT PRIMARY KEY,
                execution_attempt_id TEXT NOT NULL,
                step_number INTEGER NOT NULL,
                transition_id TEXT,
                action_type TEXT NOT NULL,
                action_attempted BOOLEAN NOT NULL DEFAULT 0,
                action_succeeded BOOLEAN NOT NULL DEFAULT 0,
                outcome_verified BOOLEAN NOT NULL DEFAULT 0,
                verification_status TEXT NOT NULL,
                expected_outcome TEXT NOT NULL,
                observed_outcome TEXT,
                verification_method TEXT NOT NULL,
                evidence_reference TEXT,
                evidence_payload_json TEXT NOT NULL DEFAULT '{}',
                failure_reason TEXT,
                verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (execution_attempt_id) REFERENCES execution_attempts(id) ON DELETE RESTRICT,
                FOREIGN KEY (transition_id) REFERENCES action_transitions(id) ON DELETE SET NULL,
                UNIQUE(execution_attempt_id, step_number)
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_outcomes_attempt ON outcome_verification_records(execution_attempt_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_outcomes_status ON outcome_verification_records(verification_status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_outcomes_trans ON outcome_verification_records(transition_id);")

        # 5. Record version 3
        conn.execute("INSERT INTO schema_version (version) VALUES (3);")

        conn.execute("COMMIT;")
        logger.info("Migration v3 successfully applied.")
    except Exception as exc:
        conn.execute("ROLLBACK;")
        logger.error(f"Migration v3 failed and was rolled back: {exc}")
        raise
    finally:
        conn.isolation_level = old_iso


def rollback_migration_v3(conn: sqlite3.Connection, force: bool = False) -> None:
    """Safely rolls back Migration v3 by dropping additive tables and removing version 3.

    Non-destructive to v1 and v2 records (page_states, elements, action_transitions,
    logical_elements, locator_candidates, etc.).

    Safety Guard:
    Refuses to roll back if any Stage 8B table contains persisted compilation,
    execution attempt, precondition, or outcome verification records, unless
    explicitly overridden with force=True.
    """
    tables_to_check = [
        "outcome_verification_records",
        "replay_precondition_evaluations",
        "execution_attempts",
        "test_compilations",
    ]
    existing_counts = {}
    for tbl in tables_to_check:
        cur = conn.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name='{tbl}';")
        if cur.fetchone():
            count = conn.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()[0]
            if count > 0:
                existing_counts[tbl] = count

    if existing_counts and not force:
        counts_str = ", ".join(f"{t}: {c}" for t, c in existing_counts.items())
        raise RuntimeError(
            f"Cannot rollback migration v3: active persisted records exist ({counts_str}). "
            "Rolling back will irreversibly destroy audit history. Pass force=True to confirm data loss."
        )

    if existing_counts and force:
        logger.warning(
            f"FORCED ROLLBACK: Dropping v3 tables with existing data ({existing_counts}). "
            "Audit records are being permanently destroyed."
        )

    old_iso = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("DROP TABLE IF EXISTS outcome_verification_records;")
        conn.execute("DROP TABLE IF EXISTS replay_precondition_evaluations;")
        conn.execute("DROP TABLE IF EXISTS execution_attempts;")
        conn.execute("DROP TABLE IF EXISTS test_compilations;")
        conn.execute("DELETE FROM schema_version WHERE version = 3;")
        conn.execute("COMMIT;")
        logger.info("Rollback migration v3 successfully applied.")
    except Exception as exc:
        conn.execute("ROLLBACK;")
        logger.error(f"Rollback migration v3 failed and was rolled back: {exc}")
        raise
    finally:
        conn.isolation_level = old_iso
