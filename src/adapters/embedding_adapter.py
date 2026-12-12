"""Embedding model adapter for text embeddings.

Supports two backends:
  * **local**  – loads a SentenceTransformer model (default, e.g.
    ``sentence-transformers/all-MiniLM-L6-v2``).
  * **litellm** – calls a LiteLLM ``/v1/embeddings`` HTTP endpoint. The model
    name is prefixed with ``litellm:`` (e.g. ``litellm:Qwen3-Embedding-0.6B``).
    The LiteLLM base URL is read from the ``LITELLM_BASE_URL`` environment
    variable (default ``http://localhost:4000``) and the API key from
    ``LITELLM_API_KEY``.
"""

import json
import logging
import math
import os
import hashlib
import pickle
import urllib.request
import urllib.error
from typing import List, Optional
from pathlib import Path


logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# CUDA / device helpers (local backend only)
# ──────────────────────────────────────────────────────────────────────────────

def _cuda_available() -> bool:
    """Return True if a CUDA-capable build of torch is available."""
    try:
        import torch
        return torch.is_available() and torch.cuda.is_available()
    except Exception:
        return False


def _resolve_device(device: Optional[str]) -> str:
    """Resolve a requested device into a concrete 'cuda'/'cpu' value."""
    if device is None or device == "auto":
        return "cuda" if _cuda_available() else "cpu"
    if device == "cuda":
        if _cuda_available():
            return "cuda"
        logger.warning("CUDA was requested but is not available. Falling back to CPU.")
        return "cpu"
    if device == "cpu":
        return "cpu"
    logger.warning("Unknown device %r requested. Falling back to 'cpu'.", device)
    return "cpu"


# ──────────────────────────────────────────────────────────────────────────────
# LiteLLM HTTP helper
# ──────────────────────────────────────────────────────────────────────────────

def _litellm_embed(
    base_url: str,
    api_key: str,
    model: str,
    texts: List[str],
) -> List[List[float]]:
    """Call LiteLLM /v1/embeddings and return a list of embedding vectors.

    Args:
        base_url: e.g. ``http://172.30.0.133:4000``
        api_key:  Bearer token (never logged).
        model:    LiteLLM model name (e.g. ``Qwen3-Embedding-0.6B``).
        texts:    List of texts to embed.

    Returns:
        List of embedding vectors (list of floats).

    Raises:
        RuntimeError: On any HTTP / parsing error.
    """
    payload = json.dumps({"model": model, "input": texts}).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/embeddings",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(
            f"LiteLLM /v1/embeddings returned HTTP {e.code}: {err_body}"
        ) from e
    except Exception as e:
        raise RuntimeError(f"LiteLLM /v1/embeddings request failed: {e}") from e

    # OpenAI-compatible shape: {"data": [{"embedding": [...]}, ...]}
    data_items = body.get("data", [])
    if not data_items:
        raise RuntimeError(f"LiteLLM returned empty data: {json.dumps(body)[:300]}")

    # Sort by index if present (LiteLLM may return out of order for batch).
    data_items.sort(key=lambda d: d.get("index", 0))
    return [d["embedding"] for d in data_items]


# ──────────────────────────────────────────────────────────────────────────────
# Adapter
# ──────────────────────────────────────────────────────────────────────────────

class EmbeddingAdapter:
    """Adapter for embedding model operations.

    The model name determines the backend:
      * ``litellm:<model>``  → HTTP call to LiteLLM (no local model loaded).
      * anything else         → local SentenceTransformer.

    Attributes:
        model_name:  The model identifier (with optional ``litellm:`` prefix).
        embedding_dim: Vector dimension. Probed on first use if not set
            explicitly. For the local backend this is read from the model.
    """

    LITELLM_PREFIX = "litellm:"

    def __init__(
        self,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        cache_dir: Optional[Path] = None,
        device: Optional[str] = None,
        embedding_dim: Optional[int] = None,
        litellm_base_url: Optional[str] = None,
        litellm_api_key: Optional[str] = None,
    ):
        self.model_name = model_name
        self.cache_dir = cache_dir
        self._embedding_dim_override = embedding_dim

        # Detect backend
        self._is_litellm = model_name.startswith(self.LITELLM_PREFIX)
        if self._is_litellm:
            self._litellm_model = model_name[len(self.LITELLM_PREFIX):]
            self.litellm_base_url = (
                litellm_base_url
                or os.environ.get("LITELLM_BASE_URL", "http://localhost:4000")
            )
            self.litellm_api_key = (
                litellm_api_key
                or os.environ.get("LITELLM_API_KEY", "")
            )
            if not self.litellm_api_key:
                logger.warning(
                    "LITELLM_API_KEY is not set. LiteLLM backend may fail "
                    "if the server requires authentication."
                )
            # No local model / device needed
            self.device = "litellm"
            self._model = None  # sentinel: never loaded for litellm
            self._embedding_dim = embedding_dim  # may be None → probe later
            logger.info(
                "EmbeddingAdapter LITELLM backend: model=%s base=%s",
                self._litellm_model, self.litellm_base_url,
            )
        else:
            self.device = _resolve_device(device)
            self._model = None
            self._embedding_dim = embedding_dim  # may be None → probe from model
            logger.info(
                "EmbeddingAdapter LOCAL backend: device=%s model=%s",
                self.device, model_name,
            )

        self._cache = {}

    # ── Public dimension accessor ──────────────────────────────────────────

    @property
    def embedding_dim(self) -> int:
        """Return the embedding vector dimension. Probes on first access if
        not yet known."""
        if self._embedding_dim is None:
            self._embedding_dim = self._probe_dimension()
        return self._embedding_dim

    def _probe_dimension(self) -> int:
        """Determine the embedding dimension by embedding a tiny probe text."""
        probe = "dimension probe"
        if self._is_litellm:
            vecs = _litellm_embed(
                self.litellm_base_url,
                self.litellm_api_key,
                self._litellm_model,
                [probe],
            )
            dim = len(vecs[0])
            logger.info("Probed LiteLLM embedding dim = %d (model=%s)", dim, self._litellm_model)
            return dim
        else:
            model = self._load_model()
            vec = model.encode(probe, convert_to_numpy=True)
            dim = len(vec)
            logger.info("Probed local embedding dim = %d (model=%s)", dim, self.model_name)
            return dim

    # ── Local model loading ────────────────────────────────────────────────

    def _load_model(self):
        """Lazy load local SentenceTransformer model."""
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
                self._model = SentenceTransformer(self.model_name, device=self.device)
            except ImportError:
                raise ImportError(
                    "sentence-transformers not installed. "
                    "Install with: pip install sentence-transformers"
                )
        return self._model

    # ── Embedding (public API) ─────────────────────────────────────────────

    def embed_text(self, text: str, use_cache: bool = True) -> List[float]:
        """Generate embedding for a single text."""
        if use_cache and self.cache_dir:
            cache_key = self._get_cache_key(text)
            cached = self._load_from_cache(cache_key)
            if cached is not None:
                return cached

        embedding = self._embed_single(text)

        if use_cache and self.cache_dir:
            self._save_to_cache(cache_key, embedding)

        return embedding

    def embed_texts(self, texts: List[str], use_cache: bool = True) -> List[List[float]]:
        """Generate embeddings for multiple texts."""
        if use_cache and self.cache_dir:
            cached_embeddings = []
            texts_to_embed = []
            indices_to_embed = []
            new_embeddings = []

            for i, text in enumerate(texts):
                cache_key = self._get_cache_key(text)
                cached = self._load_from_cache(cache_key)
                if cached is not None:
                    cached_embeddings.append((i, cached))
                else:
                    texts_to_embed.append(text)
                    indices_to_embed.append(i)

            if texts_to_embed:
                new_embeddings = self._embed_batch(texts_to_embed)
                for text, embedding in zip(texts_to_embed, new_embeddings):
                    cache_key = self._get_cache_key(text)
                    self._save_to_cache(cache_key, embedding)

            all_embeddings = [None] * len(texts)
            for i, emb in cached_embeddings:
                all_embeddings[i] = emb
            for i, emb in zip(indices_to_embed, new_embeddings):
                all_embeddings[i] = emb
            return all_embeddings
        else:
            return self._embed_batch(texts)

    # ── Backend dispatch ───────────────────────────────────────────────────

    def _embed_single(self, text: str) -> List[float]:
        if self._is_litellm:
            return _litellm_embed(
                self.litellm_base_url,
                self.litellm_api_key,
                self._litellm_model,
                [text],
            )[0]
        else:
            model = self._load_model()
            return model.encode(text, convert_to_numpy=True).tolist()

    def _embed_batch(self, texts: List[str]) -> List[List[float]]:
        if self._is_litellm:
            import time as _time
            # The LiteLLM server (Qwen3-Embedding-0.6B) cannot handle
            # multi-text batch requests. Process one text at a time.
            batch_size = 1
            max_retries = 3
            all_vecs: List[List[float]] = []
            for i in range(0, len(texts), batch_size):
                batch = texts[i:i + batch_size]
                for attempt in range(max_retries):
                    try:
                        all_vecs.extend(_litellm_embed(
                            self.litellm_base_url,
                            self.litellm_api_key,
                            self._litellm_model,
                            batch,
                        ))
                        break
                    except RuntimeError as e:
                        if attempt < max_retries - 1:
                            wait = 2.0 * (attempt + 1)
                            logger.warning(
                                "LiteLLM text %d/%d attempt %d failed: %s. "
                                "Retrying in %.0fs...",
                                i, len(texts), attempt + 1, str(e)[:100], wait,
                            )
                            _time.sleep(wait)
                        else:
                            raise
                else:
                    raise RuntimeError(
                        f"LiteLLM text {i} failed after {max_retries} attempts"
                    )
                # Small delay to prevent overloading the LiteLLM server
                if i + 1 < len(texts):
                    _time.sleep(0.05)
                if (i + 1) % 100 == 0:
                    logger.info("LiteLLM embedding progress: %d/%d", i + 1, len(texts))
            return all_vecs
        else:
            model = self._load_model()
            return model.encode(texts, convert_to_numpy=True).tolist()

    # ── Cache ──────────────────────────────────────────────────────────────

    def _get_cache_key(self, text: str) -> str:
        """Generate cache key (includes model name so different models don't
        collide)."""
        return hashlib.md5(f"{self.model_name}:{text}".encode()).hexdigest()

    def _load_from_cache(self, cache_key: str) -> Optional[List[float]]:
        if not self.cache_dir:
            return None
        cache_file = self.cache_dir / f"{cache_key}.pkl"
        if cache_file.exists():
            try:
                with open(cache_file, "rb") as f:
                    return pickle.load(f)
            except Exception:
                return None
        return None

    def _save_to_cache(self, cache_key: str, embedding: List[float]) -> None:
        if not self.cache_dir:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = self.cache_dir / f"{cache_key}.pkl"
        try:
            with open(cache_file, "wb") as f:
                pickle.dump(embedding, f)
        except Exception:
            pass
