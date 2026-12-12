"""Pydantic request/response models for the Administration API.

These contracts are intentionally thin wrappers around the existing
``src.adapters.asr_adapter.ASRServiceConfig`` so that the config endpoints
validate with the *same* rules the runtime adapter uses (no duplicated logic).
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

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
    "ProjectCreate",
    "ProjectInfo",
    "ProjectListResponse",
    "NarrationInfo",
    "UploadResponse",
    "JobCreate",
    "JobStatus",
    "JobListResponse",
    "JobLogsResponse",
    "FileEntry",
    "FileListResponse",
    "OutputFile",
    "OutputListResponse",
    "VALID_SEGMENT_DURATION_MODES",
    "normalize_settings",
    "ProjectSettingsResponse",
    "JobBatchCreate",
    "JobBatchResponse",
]


# Vector-DB backends supported by the pipeline. ``qdrant`` is recognised as a
# name for the admin UI; the runtime currently defaults to ChromaDB.
VectorDB = Literal["chromadb", "qdrant"]

# Languages offered in the settings dropdown (fa = Persian is the default).
KNOWN_LANGUAGES = ("fa", "en", "fr", "de", "auto")


class ASRConfigPayload(BaseModel):
    """Body for ``POST /api/config/asr``.

    ``services`` is the ordered failover chain (index 0 = primary). Each item
    is validated as an :class:`ASRServiceConfig`. ``_comment`` (alias of the
    ``comment`` attribute) is optional and is preserved in the JSON file for
    operator readability.
    """
    model_config = ConfigDict(populate_by_name=True)
    services: List[ASRServiceConfig] = Field(..., min_length=1)
    comment: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("_comment", "comment"),
        serialization_alias="_comment",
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
    max_scene_repeats: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Maximum number of times the same scene/time-range may be reused "
            "in an output timeline. 1 = show each scene at most once. "
            "Default: 2."
        ),
    )
    segment_duration_mode: Optional[str] = Field(  # lenient: handler rejects unknown modes to null
        default=None,
        description=(
            "Segment duration control mode. null = default behaviour. "
            "random mode: each segment duration drawn from 3-7 s (seeded); "
            "fixed mode uses segment_duration_fixed (clamped to 3-7 s).")
    )
    segment_duration_fixed: Optional[float] = Field(
        default=None, ge=0.5, le=60.0,
        description="Fixed segment duration (seconds). Clamped to 3-7 s at runtime.",
    )
    segment_duration_seed: Optional[int] = Field(
        default=None,
        description="RNG seed for reproducible 'random' segment durations.",
    )
    similarity_threshold: Optional[float] = Field(
        default=None, ge=0.0, le=1.0,
        description="Minimum cosine similarity for a narration-movie match.",
    )
    ignore_threshold: Optional[bool] = Field(
        default=None,
        description="When true, matches below similarity_threshold are kept.",
    )
    light_output_max_mb: Optional[float] = Field(
        default=None, ge=1.0, le=100.0,
        description="Size cap (MB) for lightweight re-encoded outputs. Default 19.5.",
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
    max_duration: Optional[float] = 180.0  # null = no duration cap (full podcast)
    max_scene_repeats: int = 2
    default_language: str = "fa"
    segment_duration_mode: Optional[Literal["fixed", "random", "subtitle_sync", "agentic_llm"]] = None
    segment_duration_fixed: float = 5.0
    segment_duration_seed: Optional[int] = None
    similarity_threshold: float = 0.75
    ignore_threshold: bool = True
    light_output_max_mb: float = 19.5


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
# ── Web-flow models (projects / uploads / jobs / delivery) ──────────

class ProjectCreate(BaseModel):
    """Body for ``POST /api/projects``."""
    name: str = Field(..., min_length=1, max_length=80)
    language: str = Field(default="en", min_length=2, max_length=8,
                          description="Movie language code (en/fa/...), used for ASR + collection naming.")
    id: Optional[str] = Field(default=None, max_length=80,
                             description="Explicit project id (slug). Generated from name if omitted.")


class NarrationInfo(BaseModel):
    """One uploaded narration with its subtitling state."""
    id: str
    file: str
    size_mb: float = 0.0
    language: Optional[str] = None
    has_srt: bool = False
    srt: Optional[str] = None
    created_at: Optional[str] = None


class ProjectInfo(BaseModel):
    """Body for ``GET /api/projects`` and ``GET /api/projects/{id}``."""
    id: str
    name: str
    language: Optional[str] = None
    path: str
    created_at: Optional[str] = None
    movie: Optional[str] = None
    srt: Optional[str] = None
    narrations: List[NarrationInfo] = Field(default_factory=list)
    jobs_total: int = 0
    jobs_active: int = 0


class ProjectListResponse(BaseModel):
    projects_root: str
    projects: List[ProjectInfo] = Field(default_factory=list)


class UploadResponse(BaseModel):
    """Response for movie / srt / narration uploads."""
    project: str
    kind: str  # movie | srt | narration
    file: str
    size_mb: float
    language: Optional[str] = None
    job: Optional["JobStatus"] = None  # auto-queued job (narration transcription)


class JobCreate(BaseModel):
    """Body for ``POST /api/projects/{id}/jobs``."""
    type: str = Field(..., description="Job type, e.g. 'render_full'.")
    params: Dict[str, Any] = Field(default_factory=dict)
    max_retries: int = Field(default=3, ge=1, le=10)
    retry_backoff_sec: float = Field(default=10.0, ge=0.0, le=3600.0)


class JobStatus(BaseModel):
    """Body for ``GET /api/jobs/{id}`` (log tail included for listings)."""
    id: str
    project_id: str
    type: str
    params: Dict[str, Any] = Field(default_factory=dict)
    status: str  # pending | running | succeeded | failed
    attempts: int
    max_retries: int
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    result: Optional[Any] = None
    error: Optional[str] = None
    last_error: Optional[str] = None
    logs: List[Dict[str, str]] = Field(default_factory=list)

    @classmethod
    def from_job(cls, job: Any) -> "JobStatus":
        return cls(**job.to_dict())


class JobListResponse(BaseModel):
    jobs: List[JobStatus] = Field(default_factory=list)


class JobLogsResponse(BaseModel):
    """Body for ``GET /api/jobs/{id}/logs`` (full log history)."""
    id: str
    status: str
    error: Optional[str] = None
    logs: List[Dict[str, str]] = Field(default_factory=list)


class FileEntry(BaseModel):
    name: str
    path: str
    kind: str  # movie | movie_srt | narration | narration_srt | output | meta | other
    size_mb: float
    mtime: Optional[str] = None


class FileListResponse(BaseModel):
    project: str
    files: List[FileEntry] = Field(default_factory=list)


class OutputFile(BaseModel):
    name: str
    path: str
    size_mb: float
    duration_s: Optional[float] = None
    mtime: Optional[str] = None


class OutputListResponse(BaseModel):
    project: str
    outputs: List[OutputFile] = Field(default_factory=list)


# ──────────────────────────────────────────────────────────────────────────────
# Part-2 additions: per-project settings + batch job submission
# ──────────────────────────────────────────────────────────────────────────────

VALID_SEGMENT_DURATION_MODES = (
    "fixed", "random", "subtitle_sync", "agentic_llm",
)


def normalize_settings(data: Dict[str, Any],
                       fallback_max_duration: Optional[float] = None) -> Dict[str, Any]:
    """Normalize raw settings values.

    Shared by the global settings endpoint (``api.app``) and the per-project
    settings endpoint (``api.routes.projects``) so both apply identical rules:

    * ``max_duration`` <= 0 (or null)  ->  null (no cap = full podcast);
      invalid -> ``fallback_max_duration`` (or null when not given);
    * numeric keys coerced to float (dropped when invalid);
    * ``max_scene_repeats`` -> positive int (min 1, dropped when invalid);
    * ``segment_duration_seed`` -> int or null;
    * ``segment_duration_mode`` must be a known mode, unknown -> null
      (lenient contract: stale clients must not get a 422);
    * ``ignore_threshold`` -> real bool (string 'true'/'1' accepted).
    """
    out = dict(data)
    if "max_duration" in out:
        md = out["max_duration"]
        if md is None:
            out["max_duration"] = None
        else:
            try:
                out["max_duration"] = None if float(md) <= 0 else float(md)
            except (TypeError, ValueError):
                out["max_duration"] = fallback_max_duration
    for num_key in ("srt_offset", "segment_duration_fixed",
                    "similarity_threshold", "light_output_max_mb"):
        if out.get(num_key) is not None:
            try:
                out[num_key] = float(out[num_key])
            except (TypeError, ValueError):
                out.pop(num_key, None)
    if out.get("max_scene_repeats") is not None:
        try:
            out["max_scene_repeats"] = max(1, int(float(out["max_scene_repeats"])))
        except (TypeError, ValueError):
            out.pop("max_scene_repeats", None)
    if out.get("segment_duration_seed") is not None:
        try:
            out["segment_duration_seed"] = int(out["segment_duration_seed"])
        except (TypeError, ValueError):
            out["segment_duration_seed"] = None
    if out.get("segment_duration_mode") is not None:
        if out["segment_duration_mode"] not in VALID_SEGMENT_DURATION_MODES:
            out["segment_duration_mode"] = None
    if out.get("ignore_threshold") is not None:
        v = out["ignore_threshold"]
        if isinstance(v, str):
            out["ignore_threshold"] = v.strip().lower() in ("1", "true", "yes", "on")
        else:
            out["ignore_threshold"] = bool(v)
    return out


class ProjectSettingsResponse(BaseModel):
    """Body for ``GET/POST /api/projects/{id}/settings``.

    ``overrides`` is the raw per-project override file (never stores nulls);
    ``effective`` is the global settings merged with the overrides and
    normalized, i.e. exactly what the job layer will see.
    """
    project_id: str
    overrides: Dict[str, Any] = Field(default_factory=dict)
    effective: Dict[str, Any] = Field(default_factory=dict)


class JobBatchCreate(BaseModel):
    """Body for ``POST /api/projects/{id}/jobs/batch``.

    Submit several jobs in one request (e.g. all 4 narration x collection
    combos of one project).  They are submitted in order and execute
    serially in the single-worker job pool.
    """
    jobs: List[JobCreate] = Field(..., min_length=1, max_length=32)


class JobBatchResponse(BaseModel):
    project_id: str
    job_ids: List[str] = Field(default_factory=list)
    jobs: List[JobStatus] = Field(default_factory=list)
