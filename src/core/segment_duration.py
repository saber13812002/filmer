"""Segment duration control — opt-in, isolated module.

Provides 4 modes for controlling the duration of each timeline segment,
all clamped to the [3.0, 7.0] second range:

- **fixed**        : every segment uses a single configurable value.
- **random**       : each segment gets an independent random value (seeded).
- **subtitle_sync** : segment duration mirrors the matched subtitle's own
  duration (clamped to 3-7 s).
- **agentic_llm**  : an LLM suggests a duration per segment with context
  about the movie and surrounding subtitles.  Falls back to
  ``subtitle_sync`` on any error, timeout, or missing API key.

All functions are pure (no side-effects beyond LLM calls) and the entire
module can be safely deleted without affecting the rest of the pipeline.
When no duration mode is configured, callers simply skip this module and
the timeline behaves exactly as before.
"""

from __future__ import annotations

import json
import logging
import random
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DURATION_MIN = 3.0
DURATION_MAX = 7.0

VALID_MODES = ("fixed", "random", "subtitle_sync", "agentic_llm")

# Defaults for agentic_llm mode
AGENTIC_DEFAULT_MAX_CALLS = 200          # hard cap on LLM calls
AGENTIC_DEFAULT_TIMEOUT = 30.0           # per-call timeout in seconds
AGENTIC_DEFAULT_MAX_TOKENS = 150         # token budget per response
AGENTIC_SYSTEM_PROMPT = (
    "You are a video-editing assistant. You receive a movie subtitle "
    "sentence and its context, plus the narration text being matched. "
    "Respond with ONLY a single number between 3 and 7 (one decimal "
    "place allowed) representing the ideal clip duration in seconds for "
    "that subtitle sentence. Do not include any other text."
)

# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass
class SegmentDurationConfig:
    """Configuration for segment duration control.

    All fields are optional.  ``mode`` is the switch:
    when it is ``None`` (the default) no duration control is applied
    and the timeline builder behaves exactly as before.
    """

    mode: Optional[str] = None
    fixed_duration: float = 5.0                # for mode="fixed"
    random_seed: Optional[int] = None          # for mode="random"
    agentic_llm_model: str = "gpt-4o-mini"     # for mode="agentic_llm"
    agentic_llm_base_url: Optional[str] = None
    agentic_llm_api_key: Optional[str] = None
    agentic_llm_max_calls: int = AGENTIC_DEFAULT_MAX_CALLS
    agentic_llm_timeout: float = AGENTIC_DEFAULT_TIMEOUT
    agentic_llm_max_tokens: int = AGENTIC_DEFAULT_MAX_TOKENS

    def __post_init__(self):
        if self.mode is not None and self.mode not in VALID_MODES:
            raise ValueError(
                f"Invalid segment_duration_mode '{self.mode}'. "
                f"Must be one of {VALID_MODES} or None."
            )
        # Clamp fixed_duration
        self.fixed_duration = _clamp(self.fixed_duration)


# ---------------------------------------------------------------------------
# Core helpers
# ---------------------------------------------------------------------------


def _clamp(value: float, lo: float = DURATION_MIN, hi: float = DURATION_MAX) -> float:
    """Clamp *value* into [lo, hi]."""
    return max(lo, min(hi, value))


def _resolve_duration(
    mode: str,
    index: int,
    subtitle_start: float,
    subtitle_end: float,
    subtitle_text: str = "",
    narration_text: str = "",
    config: Optional[SegmentDurationConfig] = None,
    _rng: Optional[random.Random] = None,
) -> float:
    """Compute the target duration for a single segment.

    Parameters
    ----------
    mode : str
        One of ``fixed | random | subtitle_sync | agentic_llm``.
    index : int
        Position of this segment in the timeline (0-based).
    subtitle_start, subtitle_end : float
        The matched subtitle's own start / end in movie time.
    subtitle_text : str
        The matched subtitle sentence text.
    narration_text : str
        The narration sentence that triggered this match.
    config : SegmentDurationConfig, optional
        Full config (needed for agentic_llm parameters).
    _rng : random.Random, optional
        Seeded RNG (for reproducibility in random mode).

    Returns
    -------
    float
        Duration in seconds, clamped to [3, 7].
    """

    if mode == "fixed":
        cfg = config or SegmentDurationConfig()
        return _clamp(cfg.fixed_duration)

    if mode == "random":
        rng = _rng or random.Random()
        return _clamp(rng.uniform(DURATION_MIN, DURATION_MAX))

    if mode == "subtitle_sync":
        raw = subtitle_end - subtitle_start
        return _clamp(raw)

    if mode == "agentic_llm":
        cfg = config or SegmentDurationConfig()
        dur = _agentic_llm_duration(
            subtitle_start=subtitle_start,
            subtitle_end=subtitle_end,
            subtitle_text=subtitle_text,
            narration_text=narration_text,
            index=index,
            config=cfg,
        )
        if dur is not None:
            return _clamp(dur)
        # Fallback → subtitle_sync
        raw = subtitle_end - subtitle_start
        return _clamp(raw)

    raise ValueError(f"Unknown duration mode: {mode!r}")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def apply_segment_durations(
    segments: List[Any],
    mode: str,
    subtitle_entries_by_time: Optional[Dict[float, Tuple[float, str]]] = None,
    config: Optional[SegmentDurationConfig] = None,
) -> List[Any]:
    """Adjust *segments* (Pydantic ``Segment`` objects) to use the requested
    duration mode.  Returns a **new** list; the input list is not mutated.

    Parameters
    ----------
    segments : list of Segment
        Timeline segments as produced by ``build_timeline`` /
        ``build_timeline_for_narration_intervals``.
    mode : str
        ``fixed | random | subtitle_sync | agentic_llm``.
    subtitle_entries_by_time : dict, optional
        Mapping of movie-time (start) → (end, text) for the matched
        subtitle entries.  Used by ``subtitle_sync`` and ``agentic_llm``
        to know the original subtitle duration and text.  If a segment's
        start time is not found here, the segment's own start/end are used
        as the subtitle range.
    config : SegmentDurationConfig, optional
        Full configuration.

    Returns
    -------
    list of Segment
        New list with adjusted ``end`` values.
    """
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode {mode!r}. Must be one of {VALID_MODES}.")

    cfg = config or SegmentDurationConfig(mode=mode)
    rng = random.Random(cfg.random_seed) if mode == "random" else None

    # Pre-compute LLM durations for agentic_llm (batch, with call limit)
    llm_cache: Dict[int, Optional[float]] = {}
    if mode == "agentic_llm":
        _precompute_agentic_durations(
            segments, subtitle_entries_by_time, cfg, llm_cache
        )

    new_segments = []
    for i, seg in enumerate(segments):
        # Determine subtitle range
        sub_start, sub_end, sub_text = _lookup_subtitle(
            seg.start, sub_start_fallback=seg.start,
            sub_end_fallback=seg.end,
            subtitle_entries_by_time=subtitle_entries_by_time,
        )

        # Narration text: not directly on Segment; pass empty (used only
        # by agentic_llm prompt, not critical).
        narration_text = getattr(seg, "narration_text", "") or ""

        if mode == "agentic_llm":
            dur = llm_cache.get(i)
            if dur is None:
                dur = _clamp(sub_end - sub_start)  # fallback
        else:
            dur = _resolve_duration(
                mode=mode,
                index=i,
                subtitle_start=sub_start,
                subtitle_end=sub_end,
                subtitle_text=sub_text,
                narration_text=narration_text,
                config=cfg,
                _rng=rng,
            )

        new_seg = seg.model_copy(update={"end": seg.start + dur})
        new_segments.append(new_seg)

    return new_segments


def _lookup_subtitle(
    seg_start: float,
    sub_start_fallback: float,
    sub_end_fallback: float,
    subtitle_entries_by_time: Optional[Dict[float, Tuple[float, str]]] = None,
) -> Tuple[float, float, str]:
    """Find the subtitle entry for a segment start time.

    Returns (start, end, text).  Falls back to the segment's own times.
    """
    if subtitle_entries_by_time:
        # Try exact match first, then nearest within 0.5 s
        if seg_start in subtitle_entries_by_time:
            end, text = subtitle_entries_by_time[seg_start]
            return seg_start, end, text
        # Nearest
        best_key = None
        best_dist = 0.5
        for key in subtitle_entries_by_time:
            dist = abs(key - seg_start)
            if dist < best_dist:
                best_dist = dist
                best_key = key
        if best_key is not None:
            end, text = subtitle_entries_by_time[best_key]
            return best_key, end, text

    return sub_start_fallback, sub_end_fallback, ""


# ---------------------------------------------------------------------------
# Agentic LLM
# ---------------------------------------------------------------------------


def _precompute_agentic_durations(
    segments: List[Any],
    subtitle_entries_by_time: Optional[Dict[float, Tuple[float, str]]],
    config: SegmentDurationConfig,
    cache: Dict[int, Optional[float]],
) -> None:
    """Call the LLM (with limits) to get a suggested duration per segment.

    Stores results in *cache* (index → duration or None on failure).
    The total number of LLM calls is capped by
    ``config.agentic_llm_max_calls``.
    """
    max_calls = config.agentic_llm_max_calls
    calls_made = 0

    for i, seg in enumerate(segments):
        if calls_made >= max_calls:
            logger.warning(
                "agentic_llm: max calls (%d) reached; "
                "remaining segments fall back to subtitle_sync",
                max_calls,
            )
            break

        sub_start, sub_end, sub_text = _lookup_subtitle(
            seg.start, seg.start, seg.end, subtitle_entries_by_time
        )
        narration_text = getattr(seg, "narration_text", "") or ""

        dur = _agentic_llm_duration(
            subtitle_start=sub_start,
            subtitle_end=sub_end,
            subtitle_text=sub_text,
            narration_text=narration_text,
            index=i,
            config=config,
        )
        cache[i] = dur
        calls_made += 1


def _agentic_llm_duration(
    subtitle_start: float,
    subtitle_end: float,
    subtitle_text: str,
    narration_text: str,
    index: int,
    config: SegmentDurationConfig,
) -> Optional[float]:
    """Single LLM call to get a suggested duration.

    Returns a float in [0, ∞) (caller clamps) or ``None`` on failure.
    """
    base_url = config.agentic_llm_base_url
    api_key = config.agentic_llm_api_key
    model = config.agentic_llm_model

    # Quick guard: no API key or base URL → immediate fallback
    if not base_url or not api_key:
        logger.debug("agentic_llm: no base_url/api_key; skipping LLM call")
        return None

    user_prompt = (
        f"Movie subtitle at {subtitle_start:.1f}s–{subtitle_end:.1f}s "
        f"(duration {subtitle_end - subtitle_start:.1f}s):\n"
        f"  \"{subtitle_text}\"\n"
        f"Narration being matched:\n  \"{narration_text}\"\n"
        f"Segment index: {index}\n"
        f"Recommend a clip duration in seconds (3–7)."
    )

    try:
        import urllib.request

        payload = json.dumps({
            "model": model,
            "messages": [
                {"role": "system", "content": AGENTIC_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": config.agentic_llm_max_tokens,
            "temperature": 0.3,
        }).encode("utf-8")

        req = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=config.agentic_llm_timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))

        text = body["choices"][0]["message"]["content"].strip()
        # Extract the number
        num_str = text.replace(",", ".").split()[0] if text else ""
        duration = float(num_str)
        if duration < 0 or duration > 30:
            logger.warning(
                "agentic_llm: implausible value %s for segment %d; "
                "falling back",
                text, index,
            )
            return None
        logger.debug("agentic_llm: segment %d → %s s", index, duration)
        return duration

    except Exception as exc:
        logger.warning(
            "agentic_llm: call failed for segment %d (%s); "
            "falling back to subtitle_sync",
            index, exc,
        )
        return None


# ---------------------------------------------------------------------------
# Factory helper
# ---------------------------------------------------------------------------


def from_project_options(opts: dict) -> Optional[SegmentDurationConfig]:
    """Build a ``SegmentDurationConfig`` from a project-options dict.

    Returns ``None`` when no duration mode is configured, so the caller
    can skip the module entirely.
    """
    mode = opts.get("segment_duration_mode")
    if not mode:
        return None
    if mode not in VALID_MODES:
        logger.warning("Unknown segment_duration_mode %r; ignoring", mode)
        return None

    return SegmentDurationConfig(
        mode=mode,
        fixed_duration=opts.get("segment_duration_fixed", 5.0),
        random_seed=opts.get("segment_duration_seed"),
        agentic_llm_model=opts.get("agentic_llm_model", "gpt-4o-mini"),
        agentic_llm_base_url=opts.get("agentic_llm_base_url"),
        agentic_llm_api_key=opts.get("agentic_llm_api_key"),
        agentic_llm_max_calls=int(opts.get("agentic_llm_max_calls", AGENTIC_DEFAULT_MAX_CALLS)),
        agentic_llm_timeout=float(opts.get("agentic_llm_timeout", AGENTIC_DEFAULT_TIMEOUT)),
        agentic_llm_max_tokens=int(opts.get("agentic_llm_max_tokens", AGENTIC_DEFAULT_MAX_TOKENS)),
    )
