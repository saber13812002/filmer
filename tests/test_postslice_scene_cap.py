"""Tests for the post-slice scene-cap enforcement.

The segment-duration mode rewrites every final clip to ``end = start + dur``
(3-7 s).  Adjacent narration chunks often match *neighbouring* subtitle
entries whose short original ranges are disjoint (different scenes
pre-slice), but whose re-sliced 3-7 s clips overlap >= 50 % of the shorter
range - the same scene by the identity rule.  The pre-slice cap therefore
cannot see those repeats; ``enforce_final_scene_cap`` re-checks the cap on
the FINAL ranges using transitive scene clusters.

Covers:
* ``enforce_final_scene_cap`` unit behaviour: keep / substitute
  (next-ranked, re-sliced to the same duration) / drop, cap<=0 disable,
  transitive clustering (A~B~C chains), stats dict contents.
* ``final_candidates_for`` alignment of selected matches with the ranked
  candidate list of their narration slot.
* End-to-end ``build_timeline`` with a duration mode: the third clip of a
  post-slice scene is dropped and ``metadata.final_cap_stats`` is stored.
* End-to-end ``build_timeline_for_narration_intervals`` with a duration
  mode: the third clip is substituted with the next-ranked candidate of its
  narration slot and stats are stored in metadata.
* A final invariant check: no transitive scene cluster in any produced
  timeline exceeds ``max_scene_repeats``.

All tests are deterministic and offline.
"""

import pytest

from src.core.matching import Match
from src.core.timeline_builder import (
    build_timeline,
    build_timeline_for_narration_intervals,
    enforce_final_scene_cap,
    final_candidates_for,
    _ranges_same_scene,
)
from src.contracts.models.timeline import Segment, TimelineOptions
from src.utils.srt_parser import SRTEntry


def _match(sid, start, end, score, narration_time):
    return Match(
        segment_id=sid,
        start_time=start,
        end_time=end,
        similarity_score=score,
        narration_text="t",
        narration_time=narration_time,
    )


def _seg(start, end):
    return Segment(start=start, end=end)


def _max_transitive_cluster(segments, overlap_threshold: float = 0.5) -> int:
    """Largest transitive same-scene cluster among the given segments.

    Uses no segment_id (final timeline segments have none) - pure range
    identity, the same rule the cap enforcement uses for raw ranges.
    """
    clusters = []
    for s in segments:
        for c in clusters:
            if any(
                _ranges_same_scene(None, s.start, s.end,
                                   None, p.start, p.end, overlap_threshold)
                for p in c
            ):
                c.append(s)
                break
        else:
            clusters.append([s])
    return max((len(c) for c in clusters), default=0)


# ---------------------------------------------------------------------------
# A post-slice "chain" fixture: three 1.5 s subtitle entries whose pairwise
# overlaps are < 50 % (different scenes pre-slice) but whose 5 s fixed
# slices are all the same scene post-slice (>= 60 % overlap).
# ---------------------------------------------------------------------------

def _chain_matches(narration_times=(0.0, 4.0, 8.0)):
    m1 = _match("S1", 100.0, 101.5, 0.90, narration_times[0])
    m2 = _match("S2", 101.0, 102.5, 0.85, narration_times[1])
    m3 = _match("S3", 102.0, 103.5, 0.80, narration_times[2])
    return m1, m2, m3


def test_chain_is_disjoint_preslice_but_same_scene_postslice():
    m1, m2, m3 = _chain_matches()
    # Pre-slice (original 1.5 s ranges): pairwise < 50 % overlap ->
    # different scenes.
    assert not _ranges_same_scene(m1.segment_id, m1.start_time, m1.end_time,
                                  m2.segment_id, m2.start_time, m2.end_time)
    assert not _ranges_same_scene(m2.segment_id, m2.start_time, m2.end_time,
                                  m3.segment_id, m3.start_time, m3.end_time)
    assert not _ranges_same_scene(m1.segment_id, m1.start_time, m1.end_time,
                                  m3.segment_id, m3.start_time, m3.end_time)
    # Post-slice (fixed 5 s from each start): all one transitive cluster.
    sliced = [_seg(m.start_time, m.start_time + 5.0) for m in (m1, m2, m3)]
    assert _max_transitive_cluster(sliced) == 3


# ---------------------------------------------------------------------------
# enforce_final_scene_cap - unit behaviour
# ---------------------------------------------------------------------------

def test_enforce_drops_exhausted_scene_without_candidates():
    segs = [_seg(100, 104), _seg(100, 104), _seg(100, 104)]
    cands = [([], 0), ([], 0), ([], 0)]
    stats = {}
    out = enforce_final_scene_cap(segs, cands, 2, stats=stats)
    assert len(out) == 2
    assert stats == {"applied": True, "kept": 2, "substitutions": 0,
                     "drops": 1, "final_segments": 2}


def test_enforce_substitutes_next_ranked_resliced_to_same_duration():
    mA = _match("A", 100.0, 105.0, 0.9, 0.0)
    mB = _match("B", 200.0, 205.0, 0.8, 8.0)
    # Three identical 5 s clips of scene A; the third slot has B as its
    # next-ranked candidate -> substituted, re-sliced to the same 5 s.
    segs = [_seg(100, 105), _seg(100, 105), _seg(100, 105)]
    cands = [([mA], 0), ([mA], 0), ([mA, mB], 0)]
    stats = {}
    out = enforce_final_scene_cap(segs, cands, 2, stats=stats)
    assert [(s.start, s.end) for s in out] == [(100.0, 105.0),
                                               (100.0, 105.0),
                                               (200.0, 205.0)]
    assert stats["substitutions"] == 1
    assert stats["drops"] == 0
    assert stats["final_segments"] == 3
    # The substitution preserved total length.
    assert sum(s.end - s.start for s in out) == pytest.approx(15.0)


def test_enforce_transitive_cluster_chain_drops_third():
    """A~B~C with only A~B and B~C pairwise same-scene: a naive pairwise
    count would allow all three, the transitive cluster must not."""
    a, b, c = _seg(100.0, 104.0), _seg(101.5, 105.5), _seg(103.0, 107.0)
    # Pairwise: A~B and B~C (62.5 %), A!~C (25 %).
    assert _ranges_same_scene(None, 100, 104, None, 101.5, 105.5)
    assert _ranges_same_scene(None, 101.5, 105.5, None, 103, 107)
    assert not _ranges_same_scene(None, 100, 104, None, 103, 107)
    cands = [([], 0), ([], 0), ([], 0)]
    stats = {}
    out = enforce_final_scene_cap([a, b, c], cands, 2, stats=stats)
    assert len(out) == 2
    assert stats["drops"] == 1


def test_enforce_disabled_when_cap_zero():
    segs = [_seg(100, 104), _seg(100, 104), _seg(100, 104)]
    stats = {}
    out = enforce_final_scene_cap(segs, [], 0, stats=stats)
    assert len(out) == 3
    assert stats["applied"] is False
    assert stats["final_segments"] == 3


def test_enforce_different_scenes_all_kept():
    segs = [_seg(100, 105), _seg(200, 205), _seg(300, 305)]
    cands = [([], 0), ([], 0), ([], 0)]
    stats = {}
    out = enforce_final_scene_cap(segs, cands, 2, stats=stats)
    assert len(out) == 3
    assert stats["drops"] == 0 and stats["substitutions"] == 0


def test_final_candidates_for_alignment():
    entries = [SRTEntry(1, 0.0, 3.0, "one"), SRTEntry(2, 3.5, 7.0, "two")]
    mB = _match("B", 200.0, 205.0, 0.8, 5.0)   # -> entry index 1
    mA = _match("A", 100.0, 105.0, 0.9, 1.0)   # -> entry index 0
    mC = _match("C", 300.0, 305.0, 0.7, 1.0)   # -> entry index 0
    mbn = {0: [mC, mA], 1: [mB]}
    selected = [mB, mA]  # deliberately out of slot order
    out = final_candidates_for(entries, mbn, selected)
    assert out[0] == ([mB], 0)
    # mA is the SECOND candidate of entry 0's ranked list -> index 1.
    assert out[1] == ([mC, mA], 1)


def test_final_candidates_for_unmatched_narration_time():
    entries = [SRTEntry(1, 0.0, 3.0, "one")]
    mX = _match("X", 100.0, 105.0, 0.9, 99.0)  # no entry covers 99.0
    out = final_candidates_for(entries, {0: []}, [mX])
    assert out == [([], 0)]


# ---------------------------------------------------------------------------
# End-to-end: build_timeline (no ranked alternatives -> drops only)
# ---------------------------------------------------------------------------

def test_build_timeline_duration_mode_postslice_drop_and_stats():
    m1, m2, m3 = _chain_matches()
    opts = TimelineOptions(max_scene_repeats=2,
                           segment_duration_mode="fixed",
                           segment_duration_fixed=5.0)
    tl = build_timeline([m1, m2, m3], "in.mp4", "n.m4a", "out.mp4",
                        options=opts)
    # Pre-slice cap lets all three through (different scenes pre-slice);
    # post-slice the third is the same scene -> dropped (no alternatives).
    assert [(s.start, s.end) for s in tl.segments] == [(100.0, 105.0),
                                                       (101.0, 106.0)]
    assert tl.metadata is not None
    stats = tl.metadata.final_cap_stats
    assert stats is not None
    assert stats["applied"] is True
    assert stats["kept"] == 2
    assert stats["substitutions"] == 0
    assert stats["drops"] == 1
    assert stats["final_segments"] == 2
    # Invariant: no transitive cluster exceeds the cap.
    assert _max_transitive_cluster(tl.segments) <= 2


def test_build_timeline_no_duration_mode_has_no_final_cap_stats():
    m1, m2, m3 = _chain_matches()
    opts = TimelineOptions(max_scene_repeats=10)
    tl = build_timeline([m1, m2, m3], "in.mp4", "n.m4a", "out.mp4",
                        options=opts)
    assert tl.metadata is not None
    assert tl.metadata.final_cap_stats is None
    # Original ranges kept intact (no duration mode).
    assert [(s.start, s.end) for s in tl.segments] == [
        (100.0, 101.5), (101.0, 102.5), (102.0, 103.5)]


def test_build_timeline_random_mode_reproducible_with_seed():
    m1, m2, m3 = _chain_matches()
    opts = TimelineOptions(max_scene_repeats=2,
                           segment_duration_mode="random",
                           segment_duration_seed=42)
    tl_a = build_timeline([_match("S1", 100.0, 101.5, 0.9, 0.0),
                           _match("S2", 101.0, 102.5, 0.85, 4.0),
                           _match("S3", 102.0, 103.5, 0.8, 8.0)],
                          "in.mp4", "n.m4a", "out.mp4", options=opts)
    tl_b = build_timeline([_match("S1", 100.0, 101.5, 0.9, 0.0),
                           _match("S2", 101.0, 102.5, 0.85, 4.0),
                           _match("S3", 102.0, 103.5, 0.8, 8.0)],
                          "in.mp4", "n.m4a", "out.mp4", options=opts)
    assert [(s.start, s.end) for s in tl_a.segments] == \
           [(s.start, s.end) for s in tl_b.segments]
    assert _max_transitive_cluster(tl_a.segments) <= 2


# ---------------------------------------------------------------------------
# End-to-end: build_timeline_for_narration_intervals (substitution possible)
# ---------------------------------------------------------------------------

def _entries3():
    return [
        SRTEntry(1, 0.0, 3.0, "one"),
        SRTEntry(2, 4.0, 7.0, "two"),
        SRTEntry(3, 8.0, 11.0, "three"),
    ]


def test_narration_intervals_duration_mode_postslice_substitution():
    entries = _entries3()
    m1, m2, m3 = _chain_matches(narration_times=(1.0, 5.5, 9.0))
    alt = _match("ALT", 500.0, 505.0, 0.6, 9.0)
    mbn = {0: [m1], 1: [m2], 2: [m3, alt]}
    opts = TimelineOptions(max_scene_repeats=2,
                           segment_duration_mode="fixed",
                           segment_duration_fixed=5.0)
    tl = build_timeline_for_narration_intervals(
        narration_entries=entries,
        matches_by_narration=mbn,
        input_video_path="in.mp4",
        narration_audio_path="n.m4a",
        output_video_path="out.mp4",
        interval_seconds=4.0,
        min_time_gap=0.0,
        options=opts,
    )
    segs = [(s.start, s.end) for s in tl.segments]
    # First two chain clips kept; the third (same scene post-slice) is
    # substituted with the next-ranked ALT candidate, re-sliced to 5 s.
    assert segs == [(100.0, 105.0), (101.0, 106.0), (500.0, 505.0)]
    stats = tl.metadata.final_cap_stats
    assert stats is not None
    assert stats["applied"] is True
    assert stats["kept"] == 2
    assert stats["substitutions"] == 1
    assert stats["drops"] == 0
    assert stats["final_segments"] == 3
    assert _max_transitive_cluster(tl.segments) <= 2


def test_narration_intervals_duration_mode_drop_when_no_alternative():
    entries = _entries3()
    m1, m2, m3 = _chain_matches(narration_times=(1.0, 5.5, 9.0))
    mbn = {0: [m1], 1: [m2], 2: [m3]}  # no alternative for the third slot
    opts = TimelineOptions(max_scene_repeats=2,
                           segment_duration_mode="fixed",
                           segment_duration_fixed=5.0)
    tl = build_timeline_for_narration_intervals(
        narration_entries=entries,
        matches_by_narration=mbn,
        input_video_path="in.mp4",
        narration_audio_path="n.m4a",
        output_video_path="out.mp4",
        interval_seconds=4.0,
        min_time_gap=0.0,
        options=opts,
    )
    segs = [(s.start, s.end) for s in tl.segments]
    assert segs == [(100.0, 105.0), (101.0, 106.0)]
    stats = tl.metadata.final_cap_stats
    assert stats is not None
    assert stats["kept"] == 2
    assert stats["substitutions"] == 0
    assert stats["drops"] == 1
    assert _max_transitive_cluster(tl.segments) <= 2


# ---------------------------------------------------------------------------
# Fragmented-cluster regression tests (post-slice cap fix, 2026-12-12)
#
# A true transitive scene can be fragmented over several bookkeeping
# clusters: a clip joins only the FIRST cluster it matches, so two
# fragments of the same scene keep separate counters and the old cap
# check (first cluster only) let the scene exceed max_scene_repeats.
# The cap must be checked against the COMBINED size of all matching
# clusters (fix in enforce_final_scene_cap, 2026-12-12).
# ---------------------------------------------------------------------------

def test_fragmented_scene_combined_size_raw_drop():
    # x1~x3 (60 % overlap) and x2~x3 (60 % overlap): x3 bridges two
    # clusters.  Old bookkeeping: x3 joined cluster 1 (size 1 < cap 2)
    # and was accepted, letting the scene reach 4 uses.  Fixed: combined
    # size 2 >= cap -> x3 is dropped (no candidates for any slot).
    segs = [_seg(0.0, 10.0), _seg(10.0, 20.0),
            _seg(4.0, 16.0), _seg(14.0, 24.0)]
    cands = [([], 0)] * 4
    stats = {}
    out = enforce_final_scene_cap(segs, cands, 2, stats=stats)
    assert [(s.start, s.end) for s in out] == [
        (0.0, 10.0), (10.0, 20.0), (14.0, 24.0)]
    assert stats["drops"] == 1
    assert stats["kept"] == 3
    assert stats["final_segments"] == 3
    assert _max_transitive_cluster(out) <= 2


def test_fragmented_scene_combined_size_substitution():
    # Same fragmented scene, but the bridging slot has a next-ranked
    # candidate in a different scene: it must be SUBSTITUTED (re-sliced
    # to the same duration), not kept and not dropped.
    orig = _match("A1", 4.0, 16.0, 0.9, narration_time=30.0)
    alt = _match("B1", 50.0, 56.0, 0.8, narration_time=30.0)
    segs = [_seg(0.0, 10.0), _seg(10.0, 20.0),
            _seg(4.0, 16.0), _seg(14.0, 24.0)]
    cands = [([], 0), ([], 0), ([orig, alt], 0), ([], 0)]
    stats = {}
    out = enforce_final_scene_cap(segs, cands, 2, stats=stats)
    # segment 3 replaced by alt re-sliced to its 12 s duration: 50 -> 62
    assert [(s.start, s.end) for s in out] == [
        (0.0, 10.0), (10.0, 20.0), (50.0, 62.0), (14.0, 24.0)]
    assert stats["substitutions"] == 1
    assert stats["drops"] == 0
    assert stats["kept"] == 3
    assert _max_transitive_cluster(out) <= 2


def test_random_invariant_no_scene_exceeds_cap():
    import random
    rng = random.Random(20261212)
    for trial in range(40):
        n = rng.randint(8, 40)
        segs = []
        for _ in range(n):
            s = rng.uniform(0.0, 200.0)
            d = rng.uniform(3.0, 7.0)
            segs.append(_seg(s, s + d))
        cands = [([], 0)] * n
        stats = {}
        out = enforce_final_scene_cap(segs, cands, 2, stats=stats)
        assert _max_transitive_cluster(out) <= 2, (
            f"trial {trial}: scene exceeded cap=2 "
            f"(in={n}, out={len(out)}, drops={stats.get('drops')})")
        assert stats["final_segments"] == len(out)
