"""Pydantic models for Project configuration"""

from typing import Optional, Literal, List
from pydantic import BaseModel, Field


class ProjectOptions(BaseModel):
    """Project processing options"""
    spoiler_safe_mode: bool = Field(default=False, description="Enable spoiler filtering")
    spoiler_risk_threshold: float = Field(
        default=0.3,
        ge=0,
        le=1,
        description="Maximum allowed spoiler risk (0-1)"
    )
    max_duration: Optional[float] = Field(None, description="Maximum output video duration in seconds")
    min_segment_length: float = Field(default=3.0, description="Minimum segment length in seconds")
    similarity_threshold: float = Field(
        default=0.75,
        ge=0,
        le=1,
        description="Minimum similarity score for segment selection"
    )
    ignore_threshold: bool = Field(
        default=False,
        description="If True, skip similarity filtering (use all matches regardless of score)"
    )
    copyright_min_gap: float = Field(
        default=30.0,
        description="Minimum time gap (s) between consecutive movie segments"
    )
    preset: Literal["quick", "standard", "spoiler_safe", "high_quality"] = Field(
        default="standard",
        description="Processing preset"
    )

    # --- Segment duration control (opt-in; None = current behaviour) ---
    segment_duration_mode: Optional[
        Literal["fixed", "random", "subtitle_sync", "agentic_llm"]
    ] = Field(
        None,
        description=(
            "Segment duration control mode. None (default) keeps existing "
            "behaviour. 'fixed', 'random', 'subtitle_sync' are offline; "
            "'agentic_llm' calls an LLM per segment with fallback."
        ),
    )
    segment_duration_fixed: float = Field(
        5.0, ge=3.0, le=7.0,
        description="Target duration for mode='fixed' (clamped 3-7 s).",
    )
    segment_duration_seed: Optional[int] = Field(
        None, description="RNG seed for mode='random' (reproducibility).",
    )
    agentic_llm_model: str = Field(
        "gpt-4o-mini", description="Model name for mode='agentic_llm'.",
    )
    agentic_llm_base_url: Optional[str] = Field(
        None, description="OpenAI-compatible base URL for mode='agentic_llm'.",
    )
    agentic_llm_api_key: Optional[str] = Field(
        None, description="API key for mode='agentic_llm'.",
    )
    agentic_llm_max_calls: int = Field(
        200, ge=1, description="Max LLM calls for mode='agentic_llm'.",
    )
    agentic_llm_timeout: float = Field(
        30.0, ge=1.0, description="Per-call timeout (s) for mode='agentic_llm'.",
    )
    agentic_llm_max_tokens: int = Field(
        150, ge=10, description="Token budget per response for mode='agentic_llm'.",
    )


class EmbeddingConfig(BaseModel):
    """Embedding model configuration"""
    model: str = Field(
        default="sentence-transformers/all-MiniLM-L6-v2",
        description="Embedding model name"
    )


class ProjectConfig(BaseModel):
    """Project workspace configuration"""
    movie_id: str = Field(..., description="IMDb ID or custom project identifier")
    movie_duration: float = Field(..., ge=0, description="Movie duration in seconds")
    movie_language: str = Field(..., description="Original language code (e.g., 'en', 'fa')")
    movie_video_path: Optional[str] = Field(None, description="Path to movie video file (optional)")
    narration_srt_files: List[str] = Field(default_factory=list, description="List of narration SRT file paths")
    options: Optional[ProjectOptions] = None
    embedding: Optional[EmbeddingConfig] = None

    class Config:
        json_schema_extra = {
            "example": {
                "movie_id": "tt0133093",
                "movie_duration": 7200.0,
                "movie_language": "en",
                "movie_video_path": "films/input/movie.mp4",
                "narration_srt_files": [
                    "films/narration/critique1.srt",
                    "films/narration/critique2.srt"
                ],
                "options": {
                    "spoiler_safe_mode": True,
                    "max_duration": 1200,
                    "similarity_threshold": 0.75,
                    "min_segment_length": 3.0,
                    "preset": "standard"
                },
                "embedding": {
                    "model": "sentence-transformers/all-MiniLM-L6-v2"
                }
            }
        }
