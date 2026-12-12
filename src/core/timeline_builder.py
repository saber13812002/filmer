"""Timeline JSON generation from matched segments"""

import json
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime
from pathlib import Path

from src.core.matching import Match, scene_usage_count
from src.utils.srt_parser import SRTEntry
from src.contracts.models.timeline import (
    Timeline,
    Segment,
    TimelineMetadata,
    TimelineOptions
)


def cap_scene_repeats(
    matches: List[Match],
    max_scene_repeats: int = 2,
    overlap_threshold: float = 0.5,
) -> List[Match]:
    """Enforce a per-scene reuse cap over an ordered, rank-sorted match list.

    Walks *matches* in order (best-ranked first for each narration slot) and
    keeps each match unless its scene (same ``segment_id`` or an overlapping
    movie-time range) has already been used ``max_scene_repeats`` times.
    Later entries for the same slot — the next-ranked alternative / search
    candidates — naturally take its place. Matches whose scene is exhausted
    are dropped. ``max_scene_repeats`` <= 0 disables the cap.
    """
    if not max_scene_repeats or max_scene_repeats <= 0:
        return list(matches)
    kept: List[Match] = []
    for m in matches:
        if scene_usage_count(m, kept, overlap_threshold) < max_scene_repeats:
            kept.append(m)
    return kept


# ---------------------------------------------------------------------------
# Post-slice scene-cap enforcement
# ---------------------------------------------------------------------------

def _ranges_same_scene(
    s_id: Optional[str], s_start: float, s_end: float,
    f_id: Optional[str], f_start: float, f_end: float,
    overlap_threshold: float = 0.5,
) -> bool:
    """Same-scene rule on raw ranges (mirrors ``is_same_scene``): same
    ``segment_id`` OR >= threshold overlap of the shorter range."""
    if s_id and f_id and s_id == f_id:
        return True
    o_start = max(s_start, f_start)
    o_end = min(s_end, f_end)
    if o_end <= o_start:
        return False
    shorter = max(1e-6, min(s_end - s_start, f_end - f_start))
    return (o_end - o_start) / shorter >= overlap_threshold


def _find_scene_clusters(
    s_id: Optional[str], start: float, end: float,
    clusters: List[List[Tuple[Optional[str], float, float]]],
    overlap_threshold: float = 0.5,
) -> List[int]:
    """Indices of *every* scene cluster the candidate is same-scene with.

    A clip can be same-scene with members of several bookkeeping clusters
    at once when a true transitive scene has been fragmented over multiple
    clusters by earlier insertions (a clip only joined the *first* cluster
    it matched).  The repeat cap must therefore be checked against the
    COMBINED size of all matching clusters; looking at a single cluster
    undercounts and lets scenes exceed ``max_scene_repeats``.
    """
    idxs: List[int] = []
    for idx, members in enumerate(clusters):
        for (fid, fs, fe) in members:
            if _ranges_same_scene(s_id, start, end, fid, fs, fe,
                                  overlap_threshold):
                idxs.append(idx)
                break
    return idxs


def _find_scene_cluster(
    s_id: Optional[str], start: float, end: float,
    clusters: List[List[Tuple[Optional[str], float, float]]],
    overlap_threshold: float = 0.5,
) -> int:
    """Index of the FIRST scene cluster the candidate belongs to, else -1.

    Kept for backwards compatibility.  Internal callers must use
    :func:`_find_scene_clusters` and account for the combined size of all
    matching clusters (see ``enforce_final_scene_cap``).
    """
    idxs = _find_scene_clusters(s_id, start, end, clusters, overlap_threshold)
    return idxs[0] if idxs else -1



def _final_scene_count(
    seg_id: Optional[str],
    start: float,
    end: float,
    final: List[Tuple[Optional[str], float, float]],
    overlap_threshold: float = 0.5,
) -> int:
    """How many already-finalized (sliced) segments are the same scene as the
    (seg_id, start, end) candidate - same ``segment_id`` OR >= threshold
    overlap of the shorter range (identical rule to ``is_same_scene``)."""
    n = 0
    for (fid, fs, fe) in final:
        if _ranges_same_scene(seg_id, start, end, fid, fs, fe,
                              overlap_threshold):
            n += 1
    return n


def final_candidates_for(
    narration_entries: List[SRTEntry],
    matches_by_narration: Dict[int, List[Match]],
    selected: List[Match],
) -> List[Tuple[List[Match], int]]:
    """Align each selected match with the ranked candidate list of its
    narration slot: returns ``[(ranked_list, current_index), ...]`` aligned
    with *selected*.  The index is the position of the selected match inside
    its slot's ranked list (0 when the match is not found - defensive)."""
    out: List[Tuple[List[Match], int]] = []
    for m in selected:
        entry_index = None
        if getattr(m, "narration_time", None) is not None:
            for idx, entry in enumerate(narration_entries):
                if entry.start_time <= m.narration_time <= entry.end_time:
                    entry_index = idx
                    break
        ranked = matches_by_narration.get(entry_index, []) if entry_index is not None else []
        cur = 0
        for j, alt in enumerate(ranked):
            if alt.segment_id == m.segment_id:
                cur = j
                break
        out.append((ranked, cur))
    return out


def enforce_final_scene_cap(
    segments: List[Segment],
    candidates: List[Tuple[List[Match], int]],
    cap: int,
    overlap_threshold: float = 0.5,
    stats: Optional[Dict] = None,
) -> List[Segment]:
    """Enforce ``max_scene_repeats`` on the FINAL (post-slice) clip ranges.

    The segment-duration mode rewrites every segment to
    ``end = start + dur`` (clamped 3-7 s).  Adjacent narration chunks often
    match neighbouring subtitle entries whose short original ranges barely
    overlap (different scene pre-slice), but whose re-sliced 3-7 s clips
    overlap >= 50 % of the shorter range - the same scene by the identity
    rule.  The pre-slice cap (which counted the original subtitle ranges)
    does not see that, so this pass re-checks the cap on the sliced ranges,
    walking the timeline in order.

    Scene identity is transitive (clusters): a clip joins an existing scene
    cluster when it is the same scene as any cluster member, and the cluster
    may hold at most ``cap`` clips.  A segment whose scene cluster is already
    full is substituted with the next-ranked candidate of the same narration
    slot (re-sliced to the *same* duration, so total output length is
    preserved); when no candidate fits, the segment is dropped.

    ``candidates`` is aligned with ``segments``: element *i* is
    ``(ranked_list, current_index)`` - the rank-sorted candidate list of
    segment *i*'s narration slot and the index of the match currently
    rendered for it.  ``cap`` <= 0 disables the pass.

    Returns the new segment list; when *stats* is given it is updated with
    ``applied / kept / substitutions / drops / final_segments``.
    """
    kept = 0
    subs = 0
    drops = 0
    if not cap or cap <= 0:
        if stats is not None:
            stats.update(applied=False, kept=len(segments), substitutions=0,
                         drops=0, final_segments=len(segments))
        return list(segments)

    clusters: List[List[Tuple[Optional[str], float, float]]] = []

    def _scene_size(s_id, s, e):
        """(combined size, matching cluster indices) of the candidate's
        scene.  A fragmented scene may span several bookkeeping clusters;
        the cap applies to their COMBINED size."""
        idxs = _find_scene_clusters(s_id, s, e, clusters, overlap_threshold)
        return sum(len(clusters[i]) for i in idxs), idxs

    def _cluster_ok(s_id, s, e):
        size, _idxs = _scene_size(s_id, s, e)
        return size < cap

    def _absorb(s_id, s, e):
        """Record an accepted clip, merging every cluster it belongs to so
        a fragmented scene is never counted twice across clusters."""
        _size, idxs = _scene_size(s_id, s, e)
        if not idxs:
            clusters.append([(s_id, s, e)])
            return
        primary = clusters[idxs[0]]
        for other in reversed(idxs[1:]):
            primary.extend(clusters[other])
            del clusters[other]
        primary.append((s_id, s, e))

    out: List[Segment] = []
    for i, seg in enumerate(segments):
        ranked, cur = candidates[i] if i < len(candidates) else ([], 0)
        if ranked:
            cur = cur if 0 <= cur < len(ranked) else 0
        dur = max(0.5, float(seg.end) - float(seg.start))
        chosen = None
        if ranked:
            # try the current selection first, then the rest best-ranked first
            order = [cur] + [j for j in range(len(ranked)) if j != cur]
            for j in order:
                m = ranked[j]
                s = float(m.start_time)
                e = s + dur
                if _cluster_ok(m.segment_id, s, e):
                    chosen = (j, m, s, e)
                    break
        if chosen is None:
            # no candidate fits: keep the raw range if it still fits, else
            # drop.  Note: the raw range joins the *existing* cluster(s) it
            # matches (not a fresh one) - otherwise un-capped raw ranges
            # would never count against each other.
            s, e = float(seg.start), float(seg.end)
            size, _idxs = _scene_size(None, s, e)
            if size < cap:
                _absorb(None, s, e)
                out.append(seg)
                kept += 1
            else:
                drops += 1
            continue
        j, m, s, e = chosen
        _absorb(m.segment_id, s, e)
        if j == cur:
            out.append(seg)
            kept += 1
        else:
            out.append(Segment(start=s, end=e, score=m.similarity_score))
            subs += 1
    if stats is not None:
        stats.update(applied=True, kept=kept, substitutions=subs, drops=drops,
                     final_segments=len(out))
    return out



def build_timeline(
    matches: List[Match],
    input_video_path: str,
    narration_audio_path: str,
    output_video_path: str,
    project_id: Optional[str] = None,
    movie_id: Optional[str] = None,
    options: Optional[TimelineOptions] = None
) -> Timeline:
    """Build Timeline JSON from matched segments
    
    Args:
        matches: List of matched segments
        input_video_path: Path to input video file
        narration_audio_path: Path to narration audio file
        output_video_path: Path to output video file
        project_id: Optional project identifier
        movie_id: Optional movie identifier
        options: Optional timeline options
        
    Returns:
        Timeline object ready for JSON serialization
    """
    # --- Scene-repeat cap: a scene/range may be used at most
    # `max_scene_repeats` times (default 2). This builder receives only the
    # final ranked list, so exhausted scenes are dropped here; the
    # interval-based builder below can substitute next-ranked alternatives.
    cap = options.max_scene_repeats if options is not None else 2
    if cap and cap > 0:
        matches = cap_scene_repeats(matches, cap)

    segments = []
    
    for match in matches:
        segment = Segment(
            start=match.start_time,
            end=match.end_time,
            score=match.similarity_score
        )
        segments.append(segment)

    # --- Segment duration control (opt-in) ---
    if options is not None and options.segment_duration_mode is not None:
        segments = _apply_duration_mode(segments, options)

    # Enforce max_duration (if set) by trimming the segment list.
    if options is not None and options.max_duration is not None:
        segments = _truncate_segments_to_max_duration(segments, options.max_duration)

    # --- Post-slice scene-cap enforcement: the duration mode rewrites clip
    # ranges to end = start + dur (3-7 s), which can make adjacent *different*
    # segments collapse into the same scene; re-check the cap on final ranges
    # (substitution is impossible here - the builder has no ranked
    # alternatives - so exhausted scenes are dropped).
    final_cap_stats: Dict = {}
    if (options is not None and options.segment_duration_mode is not None
            and cap and cap > 0 and segments):
        seg_candidates = [([m], 0) for m in matches]
        segments = enforce_final_scene_cap(segments, seg_candidates, cap,
                                           stats=final_cap_stats)

    metadata = None
    if project_id or movie_id or options:
        metadata = TimelineMetadata(
            project_id=project_id,
            movie_id=movie_id,
            generated_at=datetime.now(),
            version="1.0",
            options=options,
            final_cap_stats=final_cap_stats or None
        )
    
    timeline = Timeline(
        input=input_video_path,
        narration=narration_audio_path,
        output=output_video_path,
        segments=segments,
        metadata=metadata
    )
    
    return timeline


def save_timeline_json(timeline: Timeline, output_path: Path, minimal: bool = False) -> None:
    """Save timeline to JSON file
    
    Args:
        timeline: Timeline object
        output_path: Path to save JSON file
        minimal: If True, only include essential fields (backward compatible)
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    if minimal:
        # Create minimal version for legacy compatibility
        minimal_data = {
            "input": timeline.input,
            "narration": timeline.narration,
            "output": timeline.output,
            "segments": [
                {
                    "start": seg.start,
                    "end": seg.end
                }
                for seg in timeline.segments
            ]
        }
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(minimal_data, f, indent=2)
    else:
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(timeline.model_dump_json(indent=2, exclude_none=True))


def _truncate_segments_to_max_duration(
    segments: List[Segment],
    max_duration: Optional[float]
) -> List[Segment]:
    """Truncate a list of segments so their cumulative duration fits within
    ``max_duration``.

    Segments are iterated in order; as soon as adding the next segment would
    push the running total past ``max_duration``, the loop breaks and the
    remaining segments are dropped. If ``max_duration`` is ``None`` (or non
    positive), the list is returned unchanged.
    """
    if not max_duration or max_duration <= 0:
        return segments

    truncated: List[Segment] = []
    total = 0.0
    for seg in segments:
        dur = max(0.0, seg.end - seg.start)
        if total + dur > max_duration:
            break
        truncated.append(seg)
        total += dur
    return truncated


def _apply_duration_mode(
    segments: List[Segment],
    options: TimelineOptions,
) -> List[Segment]:
    """Apply the configured segment-duration mode to *segments*.

    This is the single integration point for the opt-in duration-control
    feature.  When ``options.segment_duration_mode`` is ``None`` the
    function is never called (guarded by the caller), so the default
    behaviour is 100 % unchanged.

    For ``subtitle_sync`` and ``agentic_llm`` modes we need the original
    subtitle entry times.  Each ``Segment.start`` / ``Segment.end`` pair
    *is* the matched subtitle's start / end (the index stage records
    ``chunk.current_start_time`` / ``chunk.current_end_time``), so we can
    build the lookup directly from the segments themselves.
    """
    from src.core.segment_duration import (
        apply_segment_durations,
        SegmentDurationConfig,
    )

    # Build subtitle lookup from the segments themselves:
    # each segment's (start, end) is the matched subtitle's (start, end).
    subtitle_entries_by_time = {
        seg.start: (seg.end, getattr(seg, "narration_text", "") or "")
        for seg in segments
    }

    cfg = SegmentDurationConfig(
        mode=options.segment_duration_mode,
        fixed_duration=getattr(options, "segment_duration_fixed", 5.0),
        random_seed=getattr(options, "segment_duration_seed", None),
        agentic_llm_model=getattr(options, "agentic_llm_model", "gpt-4o-mini"),
        agentic_llm_base_url=getattr(options, "agentic_llm_base_url", None),
        agentic_llm_api_key=getattr(options, "agentic_llm_api_key", None),
        agentic_llm_max_calls=getattr(options, "agentic_llm_max_calls", 200),
        agentic_llm_timeout=getattr(options, "agentic_llm_timeout", 30.0),
        agentic_llm_max_tokens=getattr(options, "agentic_llm_max_tokens", 150),
    )

    return apply_segment_durations(
        segments,
        mode=options.segment_duration_mode,
        subtitle_entries_by_time=subtitle_entries_by_time,
        config=cfg,
    )


def build_timeline_for_narration_intervals(
    narration_entries: List[SRTEntry],
    matches_by_narration: Dict[int, List[Match]],
    input_video_path: str,
    narration_audio_path: str,
    output_video_path: str,
    interval_seconds: float = 4.0,
    min_time_gap: float = 30.0,
    project_id: Optional[str] = None,
    movie_id: Optional[str] = None,
    options: Optional[TimelineOptions] = None
) -> Timeline:
    """Build timeline with segments for every 3-5 seconds of narration
    
    Creates segments that align with narration timing while ensuring
    movie segments are distributed (copyright compliance).
    
    Args:
        narration_entries: List of narration SRT entries
        matches_by_narration: Dictionary mapping narration entry index to list of matches (sorted by score)
        input_video_path: Path to input video file
        narration_audio_path: Path to narration audio file
        output_video_path: Path to output video file
        interval_seconds: Interval for creating segments (default: 4.0 seconds)
        min_time_gap: Minimum time gap between consecutive segments in movie time (default: 30.0)
        project_id: Optional project identifier
        movie_id: Optional movie identifier
        options: Optional timeline options
        
    Returns:
        Timeline object ready for JSON serialization
    """
    from src.core.filtering import prevent_consecutive_segments
    
    segments = []
    selected_matches = []
    last_movie_time = None
    cap = options.max_scene_repeats if options is not None else 2

    # Process narration in intervals
    current_time = 0.0
    narration_index = 0
    
    while current_time < narration_entries[-1].end_time if narration_entries else 0:
        # Find narration entry that covers current time
        current_entry = None
        for entry in narration_entries:
            if entry.start_time <= current_time <= entry.end_time:
                current_entry = entry
                break
        
        if current_entry:
            # Get matches for this narration entry
            entry_index = narration_entries.index(current_entry)
            matches = matches_by_narration.get(entry_index, [])
            
            if matches:
                # Select the best-ranked candidate that:
                #   * has NOT hit the scene-repeat cap (max_scene_repeats,
                #     default 2) — an exhausted scene falls through to the
                #     next-ranked alternative / search candidate, and
                #   * respects the copyright time gap when possible.
                selected = None

                # Pass 1: respect both the copyright gap and the scene cap.
                for match in matches:
                    if scene_usage_count(match, selected_matches) >= cap:
                        continue  # scene already used `cap` times → next-ranked
                    match_center = (match.start_time + match.end_time) / 2.0
                    if last_movie_time is not None and \
                            abs(match_center - last_movie_time) < min_time_gap:
                        continue
                    selected = match
                    break

                # Pass 2: relax the copyright gap (legacy fallback behaviour),
                # but still never exceed the scene-repeat cap.
                if selected is None:
                    for match in matches:
                        if scene_usage_count(match, selected_matches) >= cap:
                            continue
                        selected = match
                        break

                # If still None, every candidate's scene is exhausted →
                # skip this interval instead of repeating a scene.

                if selected:
                    segment = Segment(
                        start=selected.start_time,
                        end=selected.end_time,
                        score=selected.similarity_score
                    )
                    segments.append(segment)
                    selected_matches.append(selected)
                    last_movie_time = (selected.start_time + selected.end_time) / 2.0
        
        # Move to next interval
        current_time += interval_seconds
        narration_index += 1
    
    # Apply copyright compliance filter as final check
    if selected_matches:
        from src.core.filtering import prevent_consecutive_segments
        # Build alternative matches dict for fallback
        alternative_matches = {}
        for i, match in enumerate(selected_matches):
            entry_index = None
            for idx, entry in enumerate(narration_entries):
                if hasattr(match, 'narration_time') and entry.start_time <= match.narration_time <= entry.end_time:
                    entry_index = idx
                    break
            
            if entry_index is not None:
                alt_matches = matches_by_narration.get(entry_index, [])
                if len(alt_matches) > 1:
                    alternative_matches[match.segment_id] = alt_matches[1:]  # Skip first (best)
        
        filtered_matches = prevent_consecutive_segments(
            selected_matches,
            min_time_gap=min_time_gap,
            alternative_matches=alternative_matches if alternative_matches else None,
            max_scene_repeats=cap
        )
        
        # Rebuild segments from filtered matches
        segments = [
            Segment(
                start=m.start_time,
                end=m.end_time,
                score=m.similarity_score
            )
            for m in filtered_matches
        ]

    # --- Segment duration control (opt-in) ---
    if options is not None and options.segment_duration_mode is not None:
        segments = _apply_duration_mode(segments, options)

    # Enforce max_duration (if set) by trimming the segment list.
    if options is not None and options.max_duration is not None:
        segments = _truncate_segments_to_max_duration(segments, options.max_duration)

    # --- Post-slice scene-cap enforcement: the duration mode rewrites each
    # clip to end = start + dur (3-7 s).  Adjacent narration chunks can then
    # render overlapping clips of *different* segment_ids (same scene by the
    # >=50% overlap rule), so the pre-slice cap must be re-checked on the
    # final ranges.  Exhausted scenes fall to the next-ranked candidate of
    # the same narration slot (re-sliced to the same duration) or are dropped.
    final_cap_stats: Dict = {}
    if (options is not None and options.segment_duration_mode is not None
            and cap and cap > 0 and segments):
        cand_lists = final_candidates_for(narration_entries, matches_by_narration,
                                          filtered_matches)
        segments = enforce_final_scene_cap(segments, cand_lists, cap,
                                           stats=final_cap_stats)

    metadata = None
    if project_id or movie_id or options:
        metadata = TimelineMetadata(
            project_id=project_id,
            movie_id=movie_id,
            generated_at=datetime.now(),
            version="1.0",
            options=options,
            final_cap_stats=final_cap_stats or None
        )
    
    timeline = Timeline(
        input=input_video_path,
        narration=narration_audio_path,
        output=output_video_path,
        segments=segments,
        metadata=metadata
    )
    
    return timeline
