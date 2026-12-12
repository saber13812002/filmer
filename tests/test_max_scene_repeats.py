"""Tests for the ``max_scene_repeats`` scene-reuse cap.

Covers:
* ``is_same_scene`` / ``scene_usage_count`` identity rules (same chunk id or
  overlapping movie-time range).
* ``cap_scene_repeats`` over an ordered rank-sorted match list.
* ``build_timeline`` enforcing the cap (default 2, including options=None).
* ``build_timeline_for_narration_intervals`` preferring the next-ranked
  alternative when the best scene is exhausted, and skipping the interval
  when every candidate's scene is exhausted.
* ``prevent_consecutive_segments`` respecting the cap via its
  ``max_scene_repeats`` parameter.

All tests are deterministic and offline.
"""

import pytest

from src.core.matching import Match, is_same_scene, scene_usage_count
from src.core.timeline_builder import (
    build_timeline,
    build_timeline_for_narration_intervals,
    cap_scene_repeats,
)
from src.core.filtering import prevent_consecutive_segments
from src.contracts.models.timeline import TimelineOptions
from src.contracts.models.project import ProjectOptions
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


SCENE_A = (100.0, 110.0)
SCENE_B = (200.0, 210.0)
SCENE_C = (300.0, 310.0)


def _ranked_for(*scenes, narration_time):
    """Build a rank-sorted candidate list (best first) for one narration slot."""
    scores = {0: 0.9, 1: 0.8, 2: 0.7}
    out = []
    for i, (sid, (s, e)) in enumerate(
        [
            ("A", SCENE_A),
            ("B", SCENE_B),
            ("C", SCENE_C),
        ][: len(scenes)]
    ):
        out.append(_match(sid, s, e, scores[i], narration_time))
    return out


# ──────────────────────────────────────────────────────────────────────────────
# Scene identity
# ──────────────────────────────────────────────────────────────────────────────

def test_is_same_scene_rules():
    a = _match("A", 100.0, 110.0, 0.9, 0.0)
    # Same object.
    assert is_same_scene(a, a)
    # Same segment id (same indexed chunk) — even with different times.
    assert is_same_scene(a, _match("A", 500.0, 510.0, 0.5, 4.0))
    # Disjoint ranges, different ids.
    assert not is_same_scene(a, _match("B", 200.0, 210.0, 0.8, 0.0))
    # 60% overlap of the shorter range → same scene.
    assert is_same_scene(a, _match("B2", 104.0, 114.0, 0.8, 0.0))
    # 40% overlap → different scene.
    assert not is_same_scene(a, _match("B3", 106.0, 116.0, 0.8, 0.0))

    # scene_usage_count counts only same-scene matches.
    used = [a, _match("B", 200.0, 210.0, 0.8, 2.0)]
    assert scene_usage_count(a, used) == 1
    assert scene_usage_count(_match("B", 200.0, 210.0, 0.8, 2.0), used) == 1
    assert scene_usage_count(_match("C", 300.0, 310.0, 0.7, 2.0), used) == 0


# ──────────────────────────────────────────────────────────────────────────────
# Model defaults
# ──────────────────────────────────────────────────────────────────────────────

def test_max_scene_repeats_defaults():
    assert TimelineOptions().max_scene_repeats == 2
    assert ProjectOptions().max_scene_repeats == 2
    # ge=1 validation.
    with pytest.raises(Exception):
        TimelineOptions(max_scene_repeats=0)


# ──────────────────────────────────────────────────────────────────────────────
# cap_scene_repeats
# ──────────────────────────────────────────────────────────────────────────────

def test_cap_scene_repeats_drops_exhausted_scenes():
    matches = [
        _match("A", *SCENE_A, 0.9, 0.0),
        _match("A", *SCENE_A, 0.9, 4.0),
        _match("A", *SCENE_A, 0.9, 8.0),
        _match("B", *SCENE_B, 0.8, 12.0),
    ]
    kept = cap_scene_repeats(matches, max_scene_repeats=2)
    assert [(m.start_time, m.end_time) for m in kept] == [SCENE_A, SCENE_A, SCENE_B]

    kept1 = cap_scene_repeats(matches, max_scene_repeats=1)
    assert [(m.start_time, m.end_time) for m in kept1] == [SCENE_A, SCENE_B]

    # cap <= 0 disables.
    assert len(cap_scene_repeats(matches, max_scene_repeats=0)) == 4


# ──────────────────────────────────────────────────────────────────────────────
# build_timeline
# ──────────────────────────────────────────────────────────────────────────────

def test_build_timeline_caps_scene_repeats():
    matches = [
        _match("A", *SCENE_A, 0.9, 0.0),
        _match("A", *SCENE_A, 0.9, 4.0),
        _match("A", *SCENE_A, 0.9, 8.0),
        _match("B", *SCENE_B, 0.8, 12.0),
    ]

    # Explicit cap = 2 → third A is dropped, B survives.
    tl = build_timeline(
        matches, "in.mp4", "n.m4a", "out.mp4",
        options=TimelineOptions(max_scene_repeats=2),
    )
    assert [(s.start, s.end) for s in tl.segments] == [SCENE_A, SCENE_A, SCENE_B]

    # options=None → default cap of 2 still applies.
    tl2 = build_timeline(matches, "in.mp4", "n.m4a", "out.mp4")
    assert [(s.start, s.end) for s in tl2.segments] == [SCENE_A, SCENE_A, SCENE_B]

    # cap = 1 → each scene at most once.
    tl3 = build_timeline(
        matches, "in.mp4", "n.m4a", "out.mp4",
        options=TimelineOptions(max_scene_repeats=1),
    )
    assert [(s.start, s.end) for s in tl3.segments] == [SCENE_A, SCENE_B]


# ──────────────────────────────────────────────────────────────────────────────
# build_timeline_for_narration_intervals
# ──────────────────────────────────────────────────────────────────────────────

def _entries():
    """Three narration entries with gaps so each interval hits one entry."""
    return [
        SRTEntry(1, 0.0, 3.0, "one"),
        SRTEntry(2, 3.5, 7.0, "two"),
        SRTEntry(3, 7.5, 11.0, "three"),
    ]


def _build(entries, matches_by_narration, cap):
    return build_timeline_for_narration_intervals(
        narration_entries=entries,
        matches_by_narration=matches_by_narration,
        input_video_path="in.mp4",
        narration_audio_path="n.m4a",
        output_video_path="out.mp4",
        interval_seconds=2.0,
        min_time_gap=0.0,
        options=TimelineOptions(max_scene_repeats=cap),
    )


def test_narration_intervals_cap_one_prefers_alternatives():
    """cap=1: every interval keeps the best scene available, but no scene
    appears twice — the 2nd/3rd slots fall to the next-ranked candidates."""
    entries = _entries()
    mbn = {
        0: _ranked_for("A", "B", "C", narration_time=0.0),
        1: _ranked_for("A", "B", "C", narration_time=4.0),
        2: _ranked_for("A", "B", "C", narration_time=8.0),
    }
    tl = _build(entries, mbn, cap=1)
    segs = [(s.start, s.end) for s in tl.segments]
    # Six 2-second intervals; only three distinct scenes exist → 3 segments,
    # each scene exactly once, in rank order.
    assert segs == [SCENE_A, SCENE_B, SCENE_C]


def test_narration_intervals_cap_two_allows_double_use():
    """cap=2: each scene may be used twice before falling to the next rank."""
    entries = _entries()
    mbn = {
        0: _ranked_for("A", "B", "C", narration_time=0.0),
        1: _ranked_for("A", "B", "C", narration_time=4.0),
        2: _ranked_for("A", "B", "C", narration_time=8.0),
    }
    tl = _build(entries, mbn, cap=2)
    segs = [(s.start, s.end) for s in tl.segments]
    # A,A (entry 0 slots) then B,B (entry 1) then C,C (entry 2).
    assert segs == [SCENE_A, SCENE_A, SCENE_B, SCENE_B, SCENE_C, SCENE_C]


def test_narration_intervals_skips_when_all_scenes_exhausted():
    """cap=1 with only two scenes for three slots: the third slot is skipped
    rather than repeating a scene."""
    entries = _entries()
    mbn = {
        0: _ranked_for("A", "B", narration_time=0.0),
        1: _ranked_for("A", "B", narration_time=4.0),
        2: _ranked_for("A", "B", narration_time=8.0),
    }
    tl = _build(entries, mbn, cap=1)
    segs = [(s.start, s.end) for s in tl.segments]
    assert segs == [SCENE_A, SCENE_B]


# ──────────────────────────────────────────────────────────────────────────────
# prevent_consecutive_segments with cap
# ──────────────────────────────────────────────────────────────────────────────

def test_prevent_consecutive_segments_respects_cap():
    m1 = _match("X", 100.0, 110.0, 0.9, 0.0)
    m2 = _match("X", 100.0, 110.0, 0.9, 10.0)
    m3 = _match("Z", 500.0, 510.0, 0.8, 20.0)

    # No cap (legacy behaviour): all kept.
    out = prevent_consecutive_segments([m1, m2, m3], min_time_gap=0.0)
    assert [m.segment_id for m in out] == ["X", "X", "Z"]

    # cap=1: the second X is exhausted → its alternative (Z) is preferred.
    out2 = prevent_consecutive_segments(
        [m1, m2, m3],
        min_time_gap=0.0,
        alternative_matches={"X": [m3]},
        max_scene_repeats=1,
    )
    assert [m.segment_id for m in out2] == ["X", "Z"]

    # cap=1 with no alternative available → the exhausted match is skipped.
    out3 = prevent_consecutive_segments(
        [m1, m2],
        min_time_gap=0.0,
        max_scene_repeats=1,
    )
    assert [m.segment_id for m in out3] == ["X"]

    # cap=2: the second X is allowed.
    out4 = prevent_consecutive_segments(
        [m1, m2, m3],
        min_time_gap=0.0,
        max_scene_repeats=2,
    )
    assert [m.segment_id for m in out4] == ["X", "X", "Z"]
