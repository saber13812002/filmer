"""Qdrant vector database adapter.

Mirrors the interface used by ``ChromaDBAdapter`` so that
:class:`src.stages.index.IndexStage` and :class:`src.stages.search.SearchStage`
can swap backends without code changes. The common, backend-agnostic surface
is::

    upsert_chunks(chunks, embeddings, metadatas, ids)   # write points
    query(embedding, n_results=3, where=None)           # read points
    count()                                             # number of points
    close()                                             # release resources

Security
--------
The Qdrant API key is **never** hardcoded and is **never** embedded in error
messages. It is read from the environment variable named by ``api_key_env``
(default ``QDRANT_API_KEY``). The ``url`` is read from ``host_env``
(default ``QDRANT_URL``) when not passed explicitly. Any error that mentions
the connection target masks the key (the key is not part of the URL, but we
defensively scrub it).

The ``qdrant_client`` package is imported **lazily** inside the methods that
need it so that importing this module never requires ``qdrant-client`` to be
installed.
"""

import os
import uuid
from typing import Any, Dict, List, Optional


class VectorDBError(Exception):
    """Raised when a vector-DB operation fails for an operational reason.

    The message is safe to surface to users: it never contains an API key.
    """


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _mask_value(value: str) -> str:
    """Mask a secret, keeping first 3 and last 4 chars (matches api/app.py)."""
    if not value:
        return ""
    value = str(value).strip()
    if len(value) <= 7:
        return "****"
    return f"{value[:3]}…{value[-4:]}"


def _safe_error(url: str, api_key: Optional[str], message: str) -> str:
    """Build an error message that never leaks the API key."""
    msg = f"{message} (url={url})"
    if api_key:
        # Defensive scrub: replace the raw key with its masked form if it
        # somehow appears in the message (e.g. echoed by a library).
        masked = _mask_value(api_key)
        if api_key in msg:
            msg = msg.replace(api_key, masked)
    return msg


def _import_qdrant_client():
    """Import ``qdrant_client`` lazily; raise a clear ImportError on failure."""
    try:
        import qdrant_client  # noqa: WPS433 (lazy by design)
        from qdrant_client.models import (  # noqa: WPS433
            Distance,
            VectorParams,
        )
    except ImportError as e:  # pragma: no cover - environment dependent
        raise ImportError(
            "qdrant-client is not installed. Install it with: "
            "pip install qdrant-client"
        ) from e
    return qdrant_client, Distance, VectorParams


# ──────────────────────────────────────────────────────────────────────────────
# Adapter
# ──────────────────────────────────────────────────────────────────────────────


# Namespace for deriving deterministic Qdrant point IDs from arbitrary string
# chunk ids (e.g. "movie_000000"). Qdrant only accepts unsigned-int or UUID
# point ids, so non-UUID string ids are hashed into a stable uuid5.
_QDRANT_ID_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")  # NS_DNS


def _to_qdrant_point_id(chunk_id: str) -> str:
    """Return ``chunk_id`` if it is already a valid Qdrant point id (uint or
    UUID); otherwise a deterministic ``uuid5`` derived from it."""
    text = str(chunk_id)
    try:
        int(text)
        return text  # already a valid unsigned integer
    except (TypeError, ValueError):
        pass
    try:
        uuid.UUID(text)
        return text  # already a valid UUID
    except (TypeError, ValueError, AttributeError):
        return str(uuid.uuid5(_QDRANT_ID_NAMESPACE, text))


class QdrantAdapter:
    """Adapter for Qdrant vector database operations.

    Interface mirrors :class:`ChromaDBAdapter` so stages can swap backends.

    Args:
        collection_name: Name of the Qdrant collection.
        url: Qdrant server URL (e.g. ``http://localhost:6333``). When ``None``,
            read from the env var named by ``host_env`` (default ``QDRANT_URL``),
            falling back to ``http://localhost:6333``.
        api_key: Qdrant API key. When ``None``, read from the env var named by
            ``api_key_env`` (default ``QDRANT_API_KEY``). May be ``None`` for a
            local, unauthenticated instance. **Never** hardcode this.
        dimension: Embedding vector dimension (default 384, matching
            ``sentence-transformers/all-MiniLM-L6-v2``).
        host_env: Name of the env var holding the server URL.
        api_key_env: Name of the env var holding the API key.
    """

    def __init__(
        self,
        collection_name: str,
        url: Optional[str] = None,
        api_key: Optional[str] = None,
        dimension: int = 384,
        host_env: str = "QDRANT_URL",
        api_key_env: str = "QDRANT_API_KEY",
    ):
        self.collection_name = collection_name
        self.dimension = dimension
        self.host_env = host_env
        self.api_key_env = api_key_env

        # Resolve URL: explicit arg -> env var -> localhost default.
        if url is None:
            url = os.environ.get(host_env, "http://localhost:6333")
        self.url = str(url).strip() or "http://localhost:6333"

        # Resolve API key: explicit arg -> env var -> None (local).
        if api_key is None:
            api_key = os.environ.get(api_key_env, "")
        self.api_key = api_key.strip() if api_key else None

        self._client = None  # created lazily on first use
        self._closed = False

    # ── Client management ────────────────────────────────────────────────────

    @property
    def client(self):
        """Lazily create (and cache) the ``QdrantClient``.

        Raises:
            VectorDBError: On connection / configuration errors. The message
                masks the API key.
        """
        if self._client is None:
            qdrant_client, _Distance, _VectorParams = _import_qdrant_client()
            try:
                self._client = qdrant_client.QdrantClient(
                    url=self.url,
                    api_key=self.api_key,
                )
            except Exception as e:  # noqa: BLE001 — surface a clear, key-safe error
                raise VectorDBError(
                    _safe_error(
                        self.url,
                        self.api_key,
                        f"Failed to connect to Qdrant: {e}",
                    )
                ) from e
        return self._client

    # ── Collection management ────────────────────────────────────────────────

    def _ensure_collection(self) -> None:
        """Create the collection if it does not already exist."""
        qdrant_client, Distance, VectorParams = _import_qdrant_client()
        try:
            if not self.client.collection_exists(self.collection_name):
                self.client.create_collection(
                    collection_name=self.collection_name,
                    vectors_config=VectorParams(
                        size=self.dimension,
                        distance=Distance.COSINE,
                    ),
                )
        except VectorDBError:
            raise
        except Exception as e:  # noqa: BLE001
            raise VectorDBError(
                _safe_error(
                    self.url,
                    self.api_key,
                    f"Failed to ensure collection '{self.collection_name}': {e}",
                )
            ) from e

    # ── Write path ───────────────────────────────────────────────────────────

    def upsert_chunks(
        self,
        chunks: List[str],
        embeddings: List[List[float]],
        metadatas: List[Dict[str, Any]],
        ids: List[str],
    ) -> None:
        """Upsert points into the collection.

        Mirrors :meth:`ChromaDBAdapter.add_chunks`.

        Args:
            chunks: List of chunk text content (stored in the payload as
                ``"document"`` for parity with the Chroma backend).
            embeddings: List of embedding vectors (length must match ``chunks``).
            metadatas: List of metadata dicts (stored as the point payload).
            ids: List of unique point IDs.
        """
        if not (len(chunks) == len(embeddings) == len(metadatas) == len(ids)):
            raise ValueError(
                "chunks, embeddings, metadatas and ids must have the same length"
            )
        if not chunks:
            return

        self._ensure_collection()

        from qdrant_client.models import PointStruct

        points = [
            PointStruct(
                id=_to_qdrant_point_id(chunk_id),
                vector=embedding,
                payload={
                    # Keep the ORIGINAL string id so query() can map results
                    # back to "movie_000000" even when the point id is a UUID.
                    "chunk_id": str(chunk_id),
                    "document": text,
                    **(metadata or {}),
                },
            )
            for chunk_id, text, embedding, metadata in zip(
                ids, chunks, embeddings, metadatas
            )
        ]

        try:
            self.client.upsert(
                collection_name=self.collection_name,
                points=points,
            )
        except VectorDBError:
            raise
        except Exception as e:  # noqa: BLE001
            raise VectorDBError(
                _safe_error(
                    self.url,
                    self.api_key,
                    f"Failed to upsert {len(points)} points into "
                    f"'{self.collection_name}': {e}",
                )
            ) from e

    # ── Read path ────────────────────────────────────────────────────────────

    def query(
        self,
        embedding: List[float],
        n_results: int = 3,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Query the collection for the ``n_results`` most similar points.

        Mirrors the shape of :meth:`ChromaDBAdapter.query` but returns a
        backend-agnostic list of dicts.

        Args:
            embedding: Query embedding vector.
            n_results: Number of results to return.
            where: Optional metadata filter. Currently a simple equality
                filter on a single ``{"key": value}`` pair (Qdrant's `must`
                match). More complex filters can be added here later.

        Returns:
            List of ``{"id": str, "score": float, "metadata": dict}`` where
            ``score`` is the similarity (cosine distance converted to
            ``1 - distance`` to match ChromaDB's convention).
        """
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        self._ensure_collection()

        qdrant_filter = None
        if where:
            conditions = []
            for key, value in where.items():
                conditions.append(
                    FieldCondition(key=key, match=MatchValue(value=value))
                )
            qdrant_filter = Filter(must=conditions) if conditions else None

        try:
            hits = self.client.query_points(
                collection_name=self.collection_name,
                query=embedding,
                limit=n_results,
                query_filter=qdrant_filter,
            )
        except VectorDBError:
            raise
        except Exception as e:  # noqa: BLE001
            raise VectorDBError(
                _safe_error(
                    self.url,
                    self.api_key,
                    f"Failed to query collection '{self.collection_name}': {e}",
                )
            ) from e

        results: List[Dict[str, Any]] = []
        for hit in (getattr(hits, "points", None) or []):
            distance = getattr(hit, "score", None)
            if distance is None:
                distance = getattr(hit, "distance", 0.0)
            # Qdrant returns cosine *distance* [0, 2]; convert to similarity.
            similarity = 1.0 - distance
            metadata = getattr(hit, "payload", None) or {}
            # Map the Qdrant point id back to the ORIGINAL string id we stored
            # during upsert (so callers get "movie_000000", not a UUID).
            point_id = getattr(hit, "id", "")
            original_id = metadata.get("chunk_id", point_id)
            results.append(
                {
                    "id": str(original_id),
                    "score": similarity,
                    "metadata": {k: v for k, v in dict(metadata).items()
                                 if k != "chunk_id"},
                }
            )
        return results

    # ── Introspection ────────────────────────────────────────────────────────

    def count(self) -> int:
        """Return the number of points in the collection."""
        try:
            info = self.client.count(
                collection_name=self.collection_name,
                exact=True,
            )
            return int(getattr(info, "count", 0))
        except VectorDBError:
            raise
        except Exception as e:  # noqa: BLE001
            raise VectorDBError(
                _safe_error(
                    self.url,
                    self.api_key,
                    f"Failed to count points in '{self.collection_name}': {e}",
                )
            ) from e

    def delete_collection(self) -> None:
        """Delete the collection (no-op if it does not exist)."""
        try:
            self.client.delete_collection(self.collection_name)
        except Exception as e:  # noqa: BLE001
            raise VectorDBError(
                _safe_error(
                    self.url,
                    self.api_key,
                    f"Failed to delete collection '{self.collection_name}': {e}",
                )
            ) from e

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def close(self) -> None:
        """Release the underlying client (idempotent)."""
        if self._client is not None and not self._closed:
            try:
                close = getattr(self._client, "close", None)
                if callable(close):
                    close()
            except Exception:  # noqa: BLE001 — best effort
                pass
        self._closed = True

    def __enter__(self) -> "QdrantAdapter":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
