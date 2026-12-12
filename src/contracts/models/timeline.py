"""Pydantic models for Timeline schema v1.0"""

from typing import Any, Dict, Optional, List, Literal
from pydantic import BaseModel, Field
from datetime import datetime


class SpoilerRisk(BaseModel):
    """Spoiler risk assessment"""
    risk: float = Field(..., ge=0, le=1, description="Spoiler risk score (0=safe, 1=severe spoiler)")
    reason: Literal["plot_twist", "ending", "character_death", "none"] = Field(
        default="none",
        description="Reason for spoiler risk"
    )
    confidence: float = Field(default=0.0, ge=0, le=1, description="Confidence in spoiler detection")


class Transitions(BaseModel):
    """Transition effects for a segment"""
    before: Optional[Literal["cut", "fade", "dissolve", "wipe"]] = None
    after: Optional[Literal["cut", "fade", "dissolve", "wipe"]] = None
    duration: Optional[float] = Field(None, description="Transition duration in seconds")


class SegmentOverlay(BaseModel):
    """Segment-specific overlay"""
    type: Literal["logo", "text", "watermark"]
    start: Optional[float] = None
    end: Optional[float] = None
    position: Optional[str] = None
    file: Optional[str] = None


class CTAInsert(BaseModel):
    """Call-to-action insertion point"""
    enabled: bool = False
    text: Optional[str] = None
    link: Optional[str] = None


class NarrationAlignment(BaseModel):
    """Narration audio alignment settings"""
    offset: Optional[float] = Field(None, description="Audio offset in seconds")
    stretch: Optional[float] = Field(None, description="Time stretch factor")


class Segment(BaseModel):
    """Video segment definition"""
    start: float = Field(..., description="Segment start time in seconds")
    end: float = Field(..., description="Segment end time in seconds")
    score: Optional[float] = Field(None, ge=0, le=1, description="Similarity score")
    priority: Optional[int] = Field(None, ge=1, le=10, description="Clip priority")
    weight: Optional[float] = Field(None, description="Scene weight")
    spoiler: Optional[SpoilerRisk] = None
    transitions: Optional[Transitions] = None
    overlays: Optional[List[SegmentOverlay]] = None
    cta_insert: Optional[CTAInsert] = None
    narration_alignment: Optional[NarrationAlignment] = None


class GlobalOverlay(BaseModel):
    """Global overlay applied to entire video"""
    type: Literal["logo", "text", "watermark"]
    position: Literal["top-left", "top-right", "bottom-left", "bottom-right", "center"]
    file: Optional[str] = None
    opacity: Optional[float] = Field(None, ge=0, le=1)
    start_time: Optional[float] = None
    end_time: Optional[float] = None


class TimelineOptions(BaseModel):
    """Timeline generation options"""
    spoiler_safe_mode: Optional[bool] = False
    spoiler_risk_threshold: Optional[float] = Field(0.3, ge=0, le=1)
    max_duration: Optional[float] = None
    min_segment_length: Optional[float] = None
    similarity_threshold: Optional[float] = None
    max_scene_repeats: int = Field(
        2,
        ge=1,
        description=(
            "Maximum number of times the same scene/time-range may be reused "
            "across the output segments. When a candidate's scene has already "
            "been used this many times, the next-ranked alternative (search) "
            "candidate is preferred instead. 1 = show each scene at most "
            "once. Default: 2."
        ),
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


class TimelineMetadata(BaseModel):
    """Timeline metadata"""
    project_id: Optional[str] = None
    movie_id: Optional[str] = None
    generated_at: Optional[datetime] = None
    version: Optional[str] = "1.0"
    options: Optional[TimelineOptions] = None
    final_cap_stats: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Statistics of the post-slice scene-cap enforcement pass "
            "(applied after the segment-duration mode rewrote clip ranges): "
            "applied, kept, substitutions, drops, final_segments."
        ),
    )


class Timeline(BaseModel):
    """Timeline JSON model - matches timeline.schema.json"""
    input: str = Field(..., description="Path to input video file")
    narration: str = Field(..., description="Path to narration audio file")
    output: str = Field(..., description="Path to output video file")
    segments: List[Segment] = Field(..., description="Array of video segments")
    global_overlays: Optional[List[GlobalOverlay]] = None
    metadata: Optional[TimelineMetadata] = None

    class Config:
        json_schema_extra = {
            "example": {
                "input": "films/input/movie.mp4",
                "narration": "films/narration/narration.m4a",
                "output": "films/output/final.mp4",
                "segments": [
                    {"start": 0.5, "end": 3.2},
                    {"start": 15.0, "end": 18.4}
                ]
            }
        }
