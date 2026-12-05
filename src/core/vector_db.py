"""Vector-DB factory.

Provides a thin, backend-agnostic factory so that stages and harnesses can
select the vector-DB backend (``chromadb`` or ``qdrant``) without duplicating
adapter-creation logic or knowing about backend-specific method signatures.

Two functions are exported:

* :func:`create_vector_db` — build a backend adapter object (the raw
  :class:`~src.adapters.chromadb_adapter.ChromaDBAdapter` or
  :class:`~src.adapters.qdrant_adapter.QdrantAdapter`).
* :func:`create_vector_db_api` — build an adapter **wrapped** so it exposes a
  single, uniform interface regardless of backend:

      .upsert_chunks(chunks, embeddings, metadatas, ids) -> None
      .query(embedding, n_results=3, where=None) -> List[dict]
      .count() -> int
      .close() -> None

  where ``query`` returns a list of ``{"id", "score", "metadata"}`` dicts
  (score = similarity, matching ChromaDB's ``1 - distance`` convention).

The Qdrant backend imports ``qdrant_client`` lazily, so merely importing this
module (or even building a *wrapped* Qdrant adapter) does **not** require
``qdrant-client`` to be installed — only the first real operation does.
"""

from typing import Any, Dict, List, Optional

from src.adapters.chromadb_adapter import ChromaDBAdapter
from src.adapters.qdrant_adapter import QdrantAdapter, VectorDBError


__all__ = ["create_vector_db", "create_vector_db_api", "VectorDBError"]


# ──────────────────────────────────────────────────────────────────────────────
# Factory
# ──────────────────────────────────────────────────────────────────────────────

def create_vector_db(kind: str, collection_name: str, **kwargs: Any):
    """Create a vector-DB adapter for the given backend.

    Args:
        kind: Backend selector. One of ``"chromadb"`` (default) or
            ``"qdrant"``.
        collection_name: Collection name (used by both backends).
        **kwargs:
            For ``chromadb``:
                * ``persist_directory`` (Path/str, optional) — on-disk storage.
            For ``qdrant``:
                * ``url`` (str, optional) — Qdrant server URL.
                * ``api_key`` (str, optional) — Qdrant API key (env fallback).
                * ``dimension`` (int, optional, default 384).
                * ``host_env`` / ``api_key_env`` (str, optional).

    Returns:
        A :class:`ChromaDBAdapter` or :class:`QdrantAdapter` instance.

    Raises:
        ValueError: If ``kind`` is not a recognized backend.
    """
    key = (kind or "chromadb").lower()

    if key == "chromadb":
        persist_directory = kwargs.get("persist_directory")
        return ChromaDBAdapter(persist_directory=persist_directory)

    if key == "qdrant":
        return QdrantAdapter(
            collection_name=collection_name,
            url=kwargs.get("url"),
            api_key=kwargs.get("api_key"),
            dimension=int(kwargs.get("dimension", 384)),
            host_env=kwargs.get("host_env", "QDRANT_URL"),
            api_key_env=kwargs.get("api_key_env", "QDRANT_API_KEY"),
        )

    raise ValueError(
        f"Unknown vector_db kind: {kind!r}. Expected 'chromadb' or 'qdrant'."
    )


# ──────────────────────────────────────────────────────────────────────────────
# Interface normalizers
# ──────────────────────────────────────────────────────────────────────────────

class _ChromaVectorDB:
    """Normalize :class:`ChromaDBAdapter` to the uniform vector-DB interface.

    The underlying ChromaDB adapter is constructed immediately (as before), so
    behavior for the default backend is byte-for-byte unchanged.
    """

    def __init__(self, collection_name: str, **kwargs: Any):
        self._collection_name = collection_name
        self._adapter = create_vector_db("chromadb", collection_name, **kwargs)

    def upsert_chunks(
        self,
        chunks: List[str],
        embeddings: List[List[float]],
        metadatas: List[Dict[str, Any]],
        ids: List[str],
    ) -> None:
        self._adapter.add_chunks(
            collection_name=self._collection_name,
            chunks=chunks,
            embeddings=embeddings,
            metadatas=metadatas,
            ids=ids,
        )

    def query(
        self,
        embedding: List[float],
        n_results: int = 3,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        raw = self._adapter.query(
            collection_name=self._collection_name,
            query_embeddings=[embedding],
            n_results=n_results,
            where=where,
        )
        results: List[Dict[str, Any]] = []
        ids = (raw.get("ids") or [[]])[0]
        metadatas = (raw.get("metadatas") or [[]])[0]
        distances = (raw.get("distances") or [[]])[0]
        for chunk_id, metadata, distance in zip(ids, metadatas, distances):
            results.append(
                {
                    "id": chunk_id,
                    "score": 1.0 - distance,
                    "metadata": dict(metadata or {}),
                }
            )
        return results

    def count(self) -> int:
        return int(self._adapter.get_or_create_collection(self._collection_name).count())

    def close(self) -> None:
        # ChromaDBAdapter has no close(); nothing to release.
        return None

    def __getattr__(self, name):
        # Forward any other attribute (e.g. .client) to the raw adapter.
        return getattr(self._adapter, name)


class _QdrantVectorDB:
    """Normalize :class:`QdrantAdapter` to the uniform vector-DB interface.

    The underlying Qdrant adapter defers its client creation, so building this
    wrapper never requires ``qdrant-client`` to be installed — only the first
    ``upsert_chunks`` / ``query`` / ``count`` does.
    """

    def __init__(self, collection_name: str, **kwargs: Any):
        self._collection_name = collection_name
        self._adapter = create_vector_db("qdrant", collection_name, **kwargs)

    def upsert_chunks(
        self,
        chunks: List[str],
        embeddings: List[List[float]],
        metadatas: List[Dict[str, Any]],
        ids: List[str],
    ) -> None:
        self._adapter.upsert_chunks(
            chunks=chunks,
            embeddings=embeddings,
            metadatas=metadatas,
            ids=ids,
        )

    def query(
        self,
        embedding: List[float],
        n_results: int = 3,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        return self._adapter.query(
            embedding=embedding,
            n_results=n_results,
            where=where,
        )

    def count(self) -> int:
        return self._adapter.count()

    def close(self) -> None:
        self._adapter.close()

    def __getattr__(self, name):
        return getattr(self._adapter, name)


def create_vector_db_api(kind: str, collection_name: str, **kwargs: Any):
    """Build a vector-DB adapter wrapped in the uniform interface.

    See :func:`create_vector_db` for the meaning of ``kind`` and ``kwargs``.

    Returns:
        An object exposing ``upsert_chunks`` / ``query`` / ``count`` /
        ``close``. ``query`` returns ``[{"id","score","metadata"}, ...]``.
    """
    key = (kind or "chromadb").lower()
    if key == "chromadb":
        return _ChromaVectorDB(collection_name, **kwargs)
    if key == "qdrant":
        return _QdrantVectorDB(collection_name, **kwargs)
    raise ValueError(
        f"Unknown vector_db kind: {kind!r}. Expected 'chromadb' or 'qdrant'."
    )
