"""Vector-DB backend tests.

These tests exercise the two vector-DB backends (ChromaDB and Qdrant) and the
failover / recovery / security behaviour required by the delivery spec. They
are **deterministic and offline**:

* ChromaDB runs fully in-process against a temporary persistence directory
  (no network).
* Qdrant tests mock the ``qdrant_client`` package via ``sys.modules`` so that
  ``qdrant-client`` does NOT need to be installed and no real server is
  contacted.
* The ASR failover scenario (Scenario 3) mocks the HTTP layer of the primary
  service so the backup succeeds; the "all fail" case asserts the aggregated
  :class:`ASRError`.

Scenario map (spec → test function):
    Scenario 1  →  test_chromadb_roundtrip
    Scenario 1  →  test_qdrant_adapter_interface
    Scenario 2  →  test_vector_db_network_timeout
    Scenario 3  →  test_failover_to_backup
    Scenario 4  →  test_node_recovery
    Scenario 5  →  test_no_api_key_leak
"""

import sys
import types

import pytest


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _make_mock_qdrant_module():
    """Build a fake ``qdrant_client`` package + ``qdrant_client.models`` module.

    The fake exposes just enough of the surface used by
    :class:`src.adapters.qdrant_adapter.QdrantAdapter` so the adapter can be
    constructed and driven without ``qdrant-client`` being installed.
    """
    qc = types.ModuleType("qdrant_client")

    class QdrantClient:  # noqa: D401 - simple test double
        def __init__(self, url=None, api_key=None, **kwargs):
            self.url = url
            self.api_key = api_key
            # Overridable per-test behaviour.
            self._collection_exists = True
            self._upsert_points = None
            self._query_hits = None
            self._count_result = 0
            self._should_raise_upsert = None
            self._should_raise_query = None

        def collection_exists(self, collection_name):
            return self._collection_exists

        def create_collection(self, collection_name, vectors_config=None):
            return True

        def upsert(self, collection_name, points):
            if self._should_raise_upsert is not None:
                raise self._should_raise_upsert
            self._upsert_points = points
            return True

        def query_points(self, collection_name, query, limit=None, query_filter=None):
            if self._should_raise_query is not None:
                raise self._should_raise_query
            return types.SimpleNamespace(points=self._query_hits or [])

        def count(self, collection_name, exact=True):
            return types.SimpleNamespace(count=self._count_result)

        def delete_collection(self, collection_name):
            return True

        def close(self):
            return None

    qc.QdrantClient = QdrantClient

    models = types.ModuleType("qdrant_client.models")

    class Distance:
        COSINE = "Cosine"
        EUCLIDEAN = "Euclidean"
        DOT = "Dot"

    class VectorParams:
        def __init__(self, size=None, distance=None, **kwargs):
            self.size = size
            self.distance = distance

    class PointStruct:
        def __init__(self, id=None, vector=None, payload=None, **kwargs):
            self.id = id
            self.vector = vector
            self.payload = payload

    class MatchValue:
        def __init__(self, value=None, **kwargs):
            self.value = value

    class FieldCondition:
        def __init__(self, key=None, match=None, **kwargs):
            self.key = key
            self.match = match

    class Filter:
        def __init__(self, must=None, **kwargs):
            self.must = must

    models.Distance = Distance
    models.VectorParams = VectorParams
    models.PointStruct = PointStruct
    models.MatchValue = MatchValue
    models.FieldCondition = FieldCondition
    models.Filter = Filter
    qc.models = models
    models.qc_parent = qc
    return qc, models


@pytest.fixture
def mock_qdrant(monkeypatch):
    """Install a mock ``qdrant_client`` into ``sys.modules`` for the test."""
    qc, models = _make_mock_qdrant_module()
    monkeypatch.setitem(sys.modules, "qdrant_client", qc)
    monkeypatch.setitem(sys.modules, "qdrant_client.models", models)
    return qc


def _attach_client(adapter, fake_client):
    """Attach a pre-built mock client so no real connection is attempted."""
    adapter._client = fake_client
    return adapter


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 1 — ChromaDB round-trip (in-process, offline)
# ──────────────────────────────────────────────────────────────────────────────

def test_chromadb_roundtrip(chroma_persist_dir):
    """Index a few chunks into a local ChromaDB and query them back."""
    from src.adapters.chromadb_adapter import ChromaDBAdapter

    adapter = ChromaDBAdapter(persist_directory=chroma_persist_dir)
    col = "test_roundtrip"

    chunks = [
        "The lighthouse keeper tends the flame at dusk.",
        "A ship guides itself by the steady beam.",
        "The sea is calm beneath the grey horizon.",
    ]
    # Fixed, tiny vectors (dimension 4). Distinct enough for an L2/cosine
    # backend to rank the first chunk nearest to its own query vector.
    embeddings = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
    ]
    metadatas = [
        {"lang": "en", "chunk": 0},
        {"lang": "en", "chunk": 1},
        {"lang": "fa", "chunk": 2},
    ]
    ids = ["movie_000000", "movie_000001", "movie_000002"]

    adapter.add_chunks(col, chunks, embeddings, metadatas, ids)

    # Count the points via the collection handle (the adapter has no count()).
    collection = adapter.get_or_create_collection(col)
    assert collection.count() == 3

    # Query back with the first chunk's own vector → it must be top-1.
    result = adapter.query(col, query_embeddings=[embeddings[0]], n_results=3)
    assert isinstance(result, dict)
    # ChromaDB query() returns NESTED per-query lists: ids[0] is the
    # full list of returned ids for the single query vector.
    assert result["ids"][0][0] == "movie_000000"
    # The document and metadata must round-trip (nested too).
    assert result["documents"][0][0] == chunks[0]
    assert result["metadatas"][0][0] == {"lang": "en", "chunk": 0}
    # The distance for the self-query must be ~0.
    assert result["distances"][0][0] == pytest.approx(0.0, abs=1e-6)

    # A metadata filter should narrow results to the FA chunk only.
    filtered = adapter.query(
        col, query_embeddings=[embeddings[0]], n_results=3, where={"lang": "fa"}
    )
    assert filtered["ids"][0] == ["movie_000002"]
    assert filtered["metadatas"][0][0] == {"lang": "fa", "chunk": 2}

    adapter.delete_collection(col)
    assert adapter.get_or_create_collection(col).count() == 0


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 1 — Qdrant adapter interface parity (mocked client, no server)
# ──────────────────────────────────────────────────────────────────────────────

def test_qdrant_adapter_interface(mock_qdrant, monkeypatch):
    """The QdrantAdapter exposes the same uniform surface as the Chroma path."""
    # Uses an in-process mock (see mock_qdrant fixture); does not require the real qdrant_client package.
    from src.adapters.qdrant_adapter import QdrantAdapter
    from qdrant_client.models import PointStruct  # mock module

    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)

    adapter = QdrantAdapter(
        collection_name="col",
        url="http://localhost:6333",
        api_key=None,
        dimension=4,
    )
    # URL resolves to the explicit arg; key resolves to None (local instance).
    assert adapter.url == "http://localhost:6333"
    assert adapter.api_key is None
    assert adapter.dimension == 4

    # The uniform interface surface must be present and callable.
    for method in ("upsert_chunks", "query", "count", "close"):
        assert callable(getattr(adapter, method)), f"missing method {method}"
    assert hasattr(adapter, "__enter__") and hasattr(adapter, "__exit__")

    fake = mock_qdrant.QdrantClient(url=adapter.url, api_key=None)
    fake._count_result = 0
    _attach_client(adapter, fake)

    # Upsert: the mock client should receive exactly 3 PointStructs, each with a
    # "document" payload key (parity with the Chroma backend) plus the metadata.
    chunks = ["alpha", "beta", "gamma"]
    embeddings = [[1.0, 0.0, 0.0, 0.0]] * 3
    metadatas = [{"chunk": 0}, {"chunk": 1}, {"chunk": 2}]
    ids = ["c0", "c1", "c2"]
    adapter.upsert_chunks(chunks, embeddings, metadatas, ids)

    assert fake._upsert_points is not None
    assert len(fake._upsert_points) == 3
    assert all(isinstance(p, PointStruct) for p in fake._upsert_points)
    assert fake._upsert_points[0].payload["document"] == "alpha"
    assert fake._upsert_points[0].payload["chunk"] == 0
    assert fake._upsert_points[2].payload["document"] == "gamma"

    # Length mismatch must be rejected before any client call.
    with pytest.raises(ValueError):
        adapter.upsert_chunks(chunks, embeddings[:1], metadatas, ids)

    # count() surfaces the mock count.
    assert adapter.count() == 0
    fake._count_result = 7
    assert adapter.count() == 7

    # query(): the mock returns hits with a cosine distance; the adapter must
    # convert distance → similarity (1 - distance) to match Chroma's convention.
    fake._query_hits = [
        types.SimpleNamespace(id="c0", score=0.1, payload={"document": "alpha", "chunk": 0}),
        types.SimpleNamespace(id="c2", score=0.9, payload={"document": "gamma", "chunk": 2}),
    ]
    results = adapter.query(embedding=[1.0, 0.0, 0.0, 0.0], n_results=2)
    assert isinstance(results, list) and len(results) == 2
    assert results[0]["id"] == "c0"
    assert results[0]["score"] == pytest.approx(0.9)  # 1 - 0.1
    assert results[1]["score"] == pytest.approx(0.1)  # 1 - 0.9
    assert results[0]["metadata"]["document"] == "alpha"

    # delete_collection + close should be no-op-safe.
    adapter.delete_collection()
    adapter.close()


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 2 — Vector-DB network timeout
# ──────────────────────────────────────────────────────────────────────────────

def test_vector_db_network_timeout(mock_qdrant, monkeypatch):
    """A connection / operation failure surfaces as a key-safe VectorDBError.

    # Uses an in-process mock (see mock_qdrant fixture); does not require the real qdrant_client package.

    We simulate a network timeout (e.g. the Qdrant host is unreachable or the
    operation times out) by making the lazy client constructor raise a
    ConnectionError. The adapter must wrap it in ``VectorDBError`` with a
    message that references the URL but never a credential.
    """
    from src.adapters.qdrant_adapter import QdrantAdapter, VectorDBError

    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.setenv("QDRANT_API_KEY", "super-secret-key-12345")

    # Make the QdrantClient constructor raise a timeout-style error.
    def _boom(url=None, api_key=None, **kwargs):
        raise ConnectionError("Connect timeout to host after 5.0s")

    mock_qdrant.QdrantClient = _boom

    adapter = QdrantAdapter(
        collection_name="col",
        url="http://qdrant.internal:6333",
        # api_key=None → resolved from QDRANT_API_KEY env (set above).
        dimension=4,
    )
    # Force the key to be the env value (adapter resolves on init).
    assert adapter.api_key == "super-secret-key-12345"

    with pytest.raises(VectorDBError) as exc_info:
        _ = adapter.client

    message = str(exc_info.value)
    assert "Connect timeout" in message
    assert "qdrant.internal:6333" in message
    # The raw key must NEVER appear in the surfaced error.
    assert "super-secret-key-12345" not in message


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 3 — ASR failover to backup
# ──────────────────────────────────────────────────────────────────────────────

def test_failover_to_backup(tmp_path, monkeypatch):
    """Primary ASR service fails → backup succeeds; all-fail → ASRError."""
    # Uses an in-process mock (see mock_qdrant fixture); does not require the real qdrant_client package.
    from src.adapters.asr_adapter import (
        ASRAdapter,
        ASRError,
        ASRServiceConfig,
    )

    primary = ASRServiceConfig(
        name="primary", base_url="http://primary:4000/v1", model="asr-primary"
    )
    backup = ASRServiceConfig(
        name="backup", base_url="http://backup:4000/v1", model="asr-backup"
    )

    # A real, tiny audio file so the "exists" check passes.
    audio = tmp_path / "narration.wav"
    audio.write_bytes(b"RIFF....fake-audio-bytes")

    adapter = ASRAdapter([primary, backup])

    calls = {"primary": 0, "backup": 0}

    def _fake_transcribe_with_service(svc, audio_path, language):
        """Simulate: primary raises, backup returns a valid result."""
        calls[svc.name] += 1
        if svc.name == "primary":
            raise RuntimeError("primary gateway: 503 Service Unavailable")
        return {
            "text": "In one of the coastal villages, an old lighthouse stands.",
            "language": "fa",
            "duration": 120.0,
            "segments": [],
        }

    # Patch the per-service method on the instance so we control failover fully.
    adapter._transcribe_with_service = _fake_transcribe_with_service  # type: ignore

    result = adapter.transcribe(audio, language="fa")
    assert result["service"] == "backup"
    assert calls["primary"] == 1
    assert calls["backup"] == 1
    assert result["language"] == "fa"

    # All services failing → ASRError carrying the per-service error map.
    # Re-populate the SAME dict the closures close over (clear() would
    # empty it and make `calls[name] += 1` raise KeyError inside the fake).
    calls.update({"primary": 0, "backup": 0})

    def _all_fail(svc, audio_path, language):
        calls[svc.name] += 1
        raise RuntimeError(f"{svc.name}: downstream timeout")

    adapter._transcribe_with_service = _all_fail  # type: ignore
    with pytest.raises(ASRError) as exc_info:
        adapter.transcribe(audio, language="fa")

    err = exc_info.value
    assert calls["primary"] == 1 and calls["backup"] == 1
    assert "All 2 ASR service(s) failed" in str(err)
    # The aggregated error must expose the per-service detail map.
    assert set(err.errors.keys()) == {"primary", "backup"}
    assert "timeout" in err.errors["primary"]
    assert "timeout" in err.errors["backup"]


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 4 — Node recovery
# ──────────────────────────────────────────────────────────────────────────────

def test_node_recovery(mock_qdrant, monkeypatch):
    """A transient collection/operation failure clears once the node recovers.

    # Uses an in-process mock (see mock_qdrant fixture); does not require the real qdrant_client package.

    We drive the adapter through a "down" node (the collection probe and
    upsert raise) and then a "recovered" node (same client, failures cleared),
    asserting that a retry after recovery succeeds.
    """
    from src.adapters.qdrant_adapter import QdrantAdapter, VectorDBError

    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)

    adapter = QdrantAdapter(
        collection_name="col", url="http://qdrant.local:6333", dimension=4
    )
    fake = mock_qdrant.QdrantClient(url=adapter.url)
    _attach_client(adapter, fake)

    # Down: the collection-existence probe raises → _ensure_collection wraps it
    # in a key-safe VectorDBError.
    class _DownNode:
        def __getattr__(self, name):
            def _raise(*a, **k):
                raise ConnectionError("node down: connection refused")
            return _raise

    fake._collection_probe = _DownNode()
    # Redirect the probe path: make collection_exists raise.
    orig_collection_exists = fake.collection_exists

    def _down_collection_exists(name):
        raise ConnectionError("node down: connection refused")

    fake.collection_exists = _down_collection_exists  # type: ignore
    with pytest.raises(VectorDBError) as down_exc:
        adapter.upsert_chunks(["x"], [[0.0] * 4], [{}], ["x"])
    assert "node down" in str(down_exc.value)
    assert "http://qdrant.local:6333" in str(down_exc.value)

    # Recovered: restore a healthy client and retry the same operation.
    healthy = mock_qdrant.QdrantClient(url=adapter.url)
    healthy._collection_exists = True
    healthy._count_result = 1
    _attach_client(adapter, healthy)
    adapter.upsert_chunks(["x"], [[0.0] * 4], [{}], ["x"])
    assert healthy._upsert_points is not None
    assert len(healthy._upsert_points) == 1
    assert adapter.count() == 1


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 5 — No API-key leak
# ──────────────────────────────────────────────────────────────────────────────

def test_no_api_key_leak(mock_qdrant, monkeypatch):
    """The raw API key never appears in any surfaced error or masked output."""
    from src.adapters.qdrant_adapter import (
        QdrantAdapter,
        VectorDBError,
        _mask_value,
        _safe_error,
    )

    secret = "sk-super-secret-abcdef1234"

    # Masking: long values keep first 3 + last 4, short values are fully masked.
    assert _mask_value(secret) == "sk-…1234"
    assert _mask_value("short") == "****"
    assert _mask_value("") == ""

    # _safe_error must scrub a key that somehow leaked into a message.
    leaked_msg = _safe_error("http://q:6333", secret, f"auth failed token={secret}")
    assert secret not in leaked_msg
    assert _mask_value(secret) in leaked_msg
    # A message that does not contain the key is returned untouched (plus URL).
    clean = _safe_error("http://q:6333", secret, "simple failure")
    assert secret not in clean
    assert "simple failure (url=http://q:6333)" == clean

    # End-to-end: a query operation that echoes the key in its error must not
    # surface the raw key.
    monkeypatch.setenv("QDRANT_API_KEY", secret)
    adapter = QdrantAdapter(collection_name="col", url="http://q:6333")
    assert adapter.api_key == secret

    fake = mock_qdrant.QdrantClient(url=adapter.url)
    fake._collection_exists = True
    # The qdrant client "echoes" the key in a 401-style failure.
    fake._should_raise_query = RuntimeError(
        f"401 Unauthorized: bad token {secret}"
    )
    _attach_client(adapter, fake)

    with pytest.raises(VectorDBError) as exc_info:
        adapter.query(embedding=[0.0, 0.0, 0.0, 0.0], n_results=1)

    message = str(exc_info.value)
    assert secret not in message
    assert _mask_value(secret) in message
    assert "http://q:6333" in message
