"""Scene-repeat statistics for interval-based timeline building.

``replay_selection_stats`` is an *instrumented copy* of the selection logic
inside ``src.core.timeline_builder.build_timeline_for_narration_intervals``
(interval walk with 4 s steps, pass 1 = gap+cap, pass 2 = cap only, then the
final ``prevent_consecutive_segments`` filter).  Given identical inputs it
produces the same selected match sequence, so callers can verify the
statistics against the real timeline:

* same segment count, and
* same ``start`` values in the same order (duration modes change ``end``
  only, never ``start``).

Reported counters
-----------------
intervals_total
    Number of narration intervals visited (walk length).
intervals_with_candidate
    Intervals whose narration entry had at least one search candidate.
dropped_no_candidates
    Intervals whose narration entry had **no** search candidates at all.
dropped_all_exhausted
    Intervals skipped because every candidate's scene had already reached
    ``max_scene_repeats`` (next-ranked substitution was impossible).
substitutions
    Intervals where the selected candidate was **not** rank 1.
substitutions_due_to_cap
    Substitutions where at least one higher-ranked candidate was skipped
    because its scene hit the repeat cap.
substitutions_due_to_gap
    Substitutions explained only by the copyright time-gap rule.
rank_histogram
    ``{"1": n1, "2": n2, ...}`` rank distribution of selected candidates.
final_filter_substitutions / final_filter_drops
    Replacements / removals done by the final
    ``prevent_consecutive_segments`` pass.
final_segments
    Segment count after the final filter (== timeline segment count).
"""

from typing import Dict, List, Optional, Tuple

from src.core.matching import Match, scene_usage_count
from src.core.filtering import prevent_consecutive_segments


def replay_selection_stats(
    narration_entries,
    matches_by_narration: Dict[int, List[Match]],
    cap: int = 2,
    interval_seconds: float = 4.0,
    min_time_gap: float = 30.0,
) -> Tuple[List[Match], Dict]:
    """Replay the interval builder's selection and count scene-reuse events.

    Returns ``(filtered_matches, stats)`` where ``filtered_matches`` is the
    exact sequence the real builder would feed into the duration mode /
    final timeline.
    """
    selected: List[Match] = []
    last_movie_time: Optional[float] = None
    stats: Dict = {
        "intervals_total": 0,
        "intervals_with_candidate": 0,
        "selected_in_walk": 0,
        "dropped_all_exhausted": 0,
        "dropped_no_candidates": 0,
        "substitutions": 0,
        "substitutions_due_to_cap": 0,
        "substitutions_due_to_gap": 0,
        "rank_histogram": {},
    }
    if not narration_entries:
        return selected, stats

    current_time = 0.0
    last_end = narration_entries[-1].end_time
    while current_time < last_end:
        current_entry = None
        for entry in narration_entries:
            if entry.start_time <= current_time <= entry.end_time:
                current_entry = entry
                break
        stats["intervals_total"] += 1

        if current_entry is not None:
            entry_index = narration_entries.index(current_entry)
            matches = matches_by_narration.get(entry_index, [])
            if not matches:
                stats["dropped_no_candidates"] += 1
            if matches:
                stats["intervals_with_candidate"] += 1
                chosen = None
                chosen_rank = None
                skipped = {}  # rank -> reason

                # Pass 1: respect both copyright gap and scene cap.
                for rank, match in enumerate(matches):
                    if scene_usage_count(match, selected) >= cap:
                        skipped[rank] = "scene_cap_exhausted"
                        continue
                    center = (match.start_time + match.end_time) / 2.0
                    if last_movie_time is not None and \
                            abs(center - last_movie_time) < min_time_gap:
                        skipped[rank] = "time_gap"
                        continue
                    chosen = match
                    chosen_rank = rank
                    break

                # Pass 2: relax the gap, still enforce the cap.
                if chosen is None:
                    for rank, match in enumerate(matches):
                        if scene_usage_count(match, selected) < cap:
                            chosen = match
                            chosen_rank = rank
                            break

                if chosen is None:
                    stats["dropped_all_exhausted"] += 1
                else:
                    selected.append(chosen)
                    last_movie_time = (chosen.start_time + chosen.end_time) / 2.0
                    stats["selected_in_walk"] += 1
                    key = str(chosen_rank + 1)
                    stats["rank_histogram"][key] = \
                        stats["rank_histogram"].get(key, 0) + 1
                    if chosen_rank > 0:
                        stats["substitutions"] += 1
                        higher_reasons = {
                            skipped[r] for r in skipped if r < chosen_rank
                        }
                        if "scene_cap_exhausted" in higher_reasons:
                            stats["substitutions_due_to_cap"] += 1
                        else:
                            stats["substitutions_due_to_gap"] += 1

        current_time += interval_seconds

    # ── final filter (identical to the builder's) ───────────────────────
    alternative_matches: Dict[str, List[Match]] = {}
    for match in selected:
        entry_index = None
        for idx, entry in enumerate(narration_entries):
            if hasattr(match, "narration_time") and \
                    entry.start_time <= match.narration_time <= entry.end_time:
                entry_index = idx
                break
        if entry_index is not None:
            alts = matches_by_narration.get(entry_index, [])
            if len(alts) > 1:
                alternative_matches[match.segment_id] = alts[1:]

    if selected:
        filtered = prevent_consecutive_segments(
            selected,
            min_time_gap=min_time_gap,
            alternative_matches=alternative_matches or None,
            max_scene_repeats=cap,
        )
    else:
        filtered = []

    # Attribute final-filter drops / substitutions by narration_time.
    used = [False] * len(selected)
    sub_final = 0
    for m in filtered:
        for i in range(len(selected)):
            if not used[i] and selected[i].narration_time == m.narration_time:
                if selected[i] is not m:
                    sub_final += 1
                used[i] = True
                break
    drop_final = sum(1 for u in used if not u)

    stats["final_filter_substitutions"] = sub_final
    stats["final_filter_drops"] = drop_final
    stats["final_segments"] = len(filtered)
    return filtered, stats


def _ranges_same_scene(a, b, overlap_threshold: float) -> bool:
    ov_s = max(a.start, b.start)
    ov_e = min(a.end, b.end)
    if ov_e <= ov_s:
        return False
    shorter = max(1e-6, min(a.end - a.start, b.end - b.start))
    return (ov_e - ov_s) / shorter >= overlap_threshold


def scene_usage_report(segments, overlap_threshold: float = 0.5) -> Dict:
    """Aggregate per-scene reuse over a finished timeline.

    ``segments`` are objects with ``start`` / ``end`` (timeline ``Segment``
    model).  Scene identity = same movie-time range with >= 50 % overlap of
    the shorter range (see ``src.core.matching.is_same_scene``).
    """
    segs = list(segments)
    max_repeats = 0
    counts = []  # (index, start, end, count)
    for i, s in enumerate(segs):
        r = 1
        for p in segs[:i]:
            if _ranges_same_scene(s, p, overlap_threshold):
                r += 1
        counts.append((i, s.start, s.end, r))
        if r > max_repeats:
            max_repeats = r
    counts_sorted = sorted(counts, key=lambda c: (-c[3], c[0]))
    return {
        "segments_total": len(segs),
        "max_scene_repeats_observed": max_repeats,
        "scenes_used_2plus_times": sum(1 for c in counts if c[3] >= 2),
        "top_scenes": [
            {"index": c[0], "start": round(c[1], 3), "end": round(c[2], 3),
             "times": c[3]}
            for c in counts_sorted[:10] if c[3] >= 2
        ] or [
            {"index": c[0], "start": round(c[1], 3), "end": round(c[2], 3),
             "times": c[3]}
            for c in counts_sorted[:5]
        ],
    }
