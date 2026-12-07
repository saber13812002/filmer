"""Pydantic request/response models for the Administration API.

These contracts are intentionally thin wrappers around the existing
``src.adapters.asr_adapter.ASRServiceConfig`` so that the config endpoints
validate with the *same* rules the runtime adapter uses (no duplicated logic).
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.adapters.asr_adapter import ASRServiceConfig

__all__ = [
    "ASRServiceConfig",          # re-exported for convenience
    "ASRConfigPayload",
    "ASRConfigResponse",
    "SettingsPayload",
    "SettingsResponse",
    "ServiceHealth",
    "HealthResponse",
    "DiscoveredModelsResponse",
]

# Vector-DB backends supported by the pipeline. ``qdrant`` is recognised as a
# name for the admin UI; the runtime currently defaults to ChromaDB.
VectorDB = Literal["chromadb", "qdrant"]

# Languages offered in the settings dropdown (fa = Persian is the default).
KNOWN_LANGUAGES = ("fa", "en", "fr", "de", "auto")


class ASRConfigPayload(BaseModel):
    """Body for ``POST /api/config/asr``.

    ``services`` is the ordered failover chain (index 0 = primary). Each item
    is validated as an :class:`ASRServiceConfig`. ``_comment`` is optional and
    is preserved in the JSON file for operator readability.
    """
    model_config = ConfigDict(populate_by_name=True)

    services: List[ASRServiceConfig] = Field(..., min_length=1)
    comment: Optional[str] = Field(
        default=None,
        alias="_comment",
        description="Optional top-level comment preserved in the JSON file.",
    )

    def as_dict(self) -> Dict[str, Any]:
        """Serialize to the on-disk JSON shape (object with ``services`` array)."""
        out: Dict[str, Any] = {}
        if self.comment is not None:
            out["_comment"] = self.comment
        out["services"] = [
            {k: v for k, v in svc.model_dump().items() if v is not None}
            for svc in self.services
        ]
        return out


class ASRConfigResponse(BaseModel):
    """Body for ``GET /api/config/asr`` — the current failover chain."""
    model_config = ConfigDict(populate_by_name=True)

    services: List[ASRServiceConfig]
    comment: Optional[str] = Field(default=None, alias="_comment")


class SettingsPayload(BaseModel):
    """Body for ``POST /api/config/settings``.

    All fields are optional on the way in so a client can PATCH a subset;
    ``model_dump(exclude_unset=True)`` in the handler merges over the defaults.
    """
    embedding_model: Optional[str] = Field(
        default=None,
        description="Sentence-transformers model id used for embedding.",
    )
    vector_db: Optional[VectorDB] = Field(
        default=None,
        description="Vector store backend (chromadb or qdrant).",
    )
    srt_offset: Optional[float] = Field(
        default=None,
        description="Seconds to shift movie SRT times before indexing.",
    )
    max_duration: Optional[float] = Field(
        default=None, ge=0,
        description="Expected maximum output video duration in seconds.",
    )
    default_language: Optional[str] = Field(
        default=None,
        description="Default ASR language code (fa/en/fr/de/auto).",
    )
    similarity_threshold: Optional[float] = Field(
        default=None, ge=0, le=1,
        description="Minimum similarity score for timeline segments (0-1).",
    )
    ignore_threshold: Optional[bool] = Field(
        default=None,
        description="When True, skip the similarity threshold filter entirely. "
                    "The highest-ranked match always appears in the timeline.",
    )

    def as_dict(self, include_unset: bool = False) -> Dict[str, Any]:
        """Serialize. When ``include_unset`` is False, only explicitly-provided
        fields are returned (used to merge a partial update over the defaults)."""
        return self.model_dump(exclude_unset=not include_unset)


class SettingsResponse(BaseModel):
    """Body for ``GET /api/config/settings`` — the full settings object."""
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    vector_db: VectorDB = "chromadb"
    srt_offset: float = 0.0
    max_duration: float = 180.0
    default_language: str = "fa"
    similarity_threshold: float = 0.75
    ignore_threshold: bool = False


class ServiceHealth(BaseModel):
    """Health of a single ASR service (mirrors ``ASRAdapter.health_check``)."""
    name: str
    status: Literal["green", "red"]
    reachable: bool
    auth_ok: bool
    models_found: int
    detail: str


class HealthResponse(BaseModel):
    """Body for ``GET /api/health``.

    ``api_key_set`` reports whether the key is present in the environment
    (boolean — never the key itself). ``api_key_masked`` is a masked form such
    as ``sk-…cdef`` when a key is present; it is empty/None when absent.
    """
    services: List[ServiceHealth]
    api_key_set: bool
    api_key_masked: Optional[str] = None
    generated_at: str


class DiscoveredModelsResponse(BaseModel):
    """Body for ``GET /api/models/discovered``."""
    models: List[Dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None
