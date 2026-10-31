from __future__ import annotations

import json
import logging
import math
from typing import Any

from browser_use.knowledge.db import DatabaseManager
from browser_use.knowledge.views import ElementDescriptor, PageState

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = 'all-MiniLM-L6-v2'


def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """Calculate cosine similarity between two float vectors."""
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0

    dot_product = sum(a * b for a, b in zip(v1, v2))
    norm_v1 = math.sqrt(sum(a * a for a in v1))
    norm_v2 = math.sqrt(sum(b * b for b in v2))

    if norm_v1 == 0.0 or norm_v2 == 0.0:
        return 0.0

    return dot_product / (norm_v1 * norm_v2)


class LocalEmbeddingEngine:
    """
    Manages local embeddings using sentence-transformers with caching and graceful degradation.
    """

    def __init__(self, model_name: str = DEFAULT_EMBEDDING_MODEL, enabled: bool = True):
        self.model_name = model_name
        self.enabled = enabled
        self._model = None
        self._initialized = False

    def _ensure_model(self):
        if not self.enabled or self._initialized:
            return

        try:
            from sentence_transformers import SentenceTransformer

            logger.info(f"Loading local embedding model: {self.model_name}")
            self._model = SentenceTransformer(self.model_name)
        except Exception as e:
            logger.warning(f"Could not load local embedding model '{self.model_name}': {e}. Degrading to lexical fallback.")
            self._model = None
        finally:
            self._initialized = True

    def embed_text(self, text: str) -> list[float] | None:
        """Embeds single text into a vector using the local model."""
        self._ensure_model()
        if not self._model:
            return None

        try:
            vector = self._model.encode(text, convert_to_numpy=True)
            return [float(x) for x in vector]
        except Exception as e:
            logger.warning(f"Embedding calculation failed: {e}")
            return None


class VectorIndex:
    """
    Persistent vector index stored in SQLite for semantic PageState and workflow retrieval.
    """

    def __init__(
        self,
        db_manager: DatabaseManager,
        embedding_engine: LocalEmbeddingEngine | None = None,
    ):
        self.db_manager = db_manager
        self.embedding_engine = embedding_engine or LocalEmbeddingEngine()
        self._init_vector_table()

    def _init_vector_table(self):
        """Creates the state_embeddings table in the database if not present."""
        with self.db_manager.connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS state_embeddings (
                    state_id TEXT PRIMARY KEY,
                    website_id TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    text_repr TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    FOREIGN KEY (state_id) REFERENCES page_states(id) ON DELETE CASCADE
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_site ON state_embeddings(website_id);")
            conn.commit()

    def build_state_text_representation(self, state: PageState, elements: list[ElementDescriptor]) -> str:
        """
        Creates a compact semantic representation of the page:
        title, route, landmark actions, and form inputs.
        """
        controls = []
        for elem in elements:
            ax = (elem.ax_name or '').strip()
            role = elem.role or elem.tag_name
            if ax:
                controls.append(f"{role} '{ax}'")

        controls_summary = ", ".join(controls[:25])
        return f"Page: {state.title}. Route: {state.url_route}. Controls: {controls_summary}"

    def index_page_state(self, state: PageState, elements: list[ElementDescriptor]) -> bool:
        """
        Generates and persists embedding for a page state if content has changed.
        Uses content_hash caching to avoid recomputing embeddings.
        """
        text_repr = self.build_state_text_representation(state, elements)

        with self.db_manager.connection() as conn:
            cur = conn.execute(
                "SELECT content_hash FROM state_embeddings WHERE state_id = ?;",
                (state.id,),
            )
            existing = cur.fetchone()
            if existing and existing['content_hash'] == state.content_hash:
                # Content has not changed, embedding is up to date
                return False

        embedding = self.embedding_engine.embed_text(text_repr)
        if not embedding:
            return False

        embedding_json = json.dumps(embedding)
        with self.db_manager.connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO state_embeddings (state_id, website_id, content_hash, text_repr, embedding_json)
                VALUES (?, ?, ?, ?, ?);
                """,
                (state.id, state.website_id, state.content_hash, text_repr, embedding_json),
            )
            conn.commit()

        logger.debug(f"Indexed vector embedding for state {state.id}")
        return True

    def reindex_website(self, website_id: str) -> int:
        """
        Embeds every state of a site by what sets it apart. Navigation repeated across the site says
        nothing about one page and drowns out what does, and only a finished run can tell them apart.
        Returns how many states were embedded.
        """
        if not self.embedding_engine.enabled:
            return 0
        with self.db_manager.connection() as conn:
            states = conn.execute(
                "SELECT id, title, url_route, content_hash FROM page_states WHERE website_id = ?;", (website_id,)
            ).fetchall()
            controls = conn.execute(
                """
                SELECT DISTINCT e.state_id, e.ax_name, COALESCE(e.role, e.tag_name) AS kind
                FROM elements e JOIN page_states p ON p.id = e.state_id
                WHERE p.website_id = ? AND e.ax_name IS NOT NULL AND TRIM(e.ax_name) != '';
                """,
                (website_id,),
            ).fetchall()
            indexed = {
                row['state_id']: row['text_repr']
                for row in conn.execute("SELECT state_id, text_repr FROM state_embeddings WHERE website_id = ?;", (website_id,))
            }

        pages_with: dict[str, set[str]] = {}
        for row in controls:
            pages_with.setdefault(row['ax_name'].strip(), set()).add(row['state_id'])
        shared_at = max(3, len(states) // 2)

        embedded = 0
        for state in states:
            own = sorted({
                f"{row['kind']} '{row['ax_name'].strip()}'"
                for row in controls
                if row['state_id'] == state['id'] and len(pages_with[row['ax_name'].strip()]) < shared_at
            })
            text = f"Page: {state['title']}. Route: {state['url_route']}. Controls: {', '.join(own[:25])}"
            if indexed.get(state['id']) == text:
                continue
            embedding = self.embedding_engine.embed_text(text)
            if not embedding:
                return embedded
            with self.db_manager.connection() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO state_embeddings (state_id, website_id, content_hash, text_repr, embedding_json)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (state['id'], website_id, state['content_hash'], text, json.dumps(embedding)),
                )
                conn.commit()
            embedded += 1
        return embedded

    def query_states(
        self,
        query: str,
        website_id: str | None = None,
        top_k: int = 5,
        similarity_threshold: float = 0.4,
    ) -> list[tuple[str, float]]:
        """
        Retrieves top_k state IDs matching the query semantically above threshold.
        Returns list of (state_id, score) sorted by descending similarity.
        """
        query_embedding = self.embedding_engine.embed_text(query)
        if not query_embedding:
            return []

        candidates = []
        with self.db_manager.connection() as conn:
            sql = "SELECT state_id, embedding_json FROM state_embeddings"
            params: list[Any] = []
            if website_id:
                sql += " WHERE website_id = ?"
                params.append(website_id)

            cur = conn.execute(sql, params)
            for row in cur.fetchall():
                state_id = row['state_id']
                emb = json.loads(row['embedding_json'])
                score = cosine_similarity(query_embedding, emb)
                if score >= similarity_threshold:
                    candidates.append((state_id, score))

        candidates.sort(key=lambda x: x[1], reverse=True)
        return candidates[:top_k]
