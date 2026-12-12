"""Unit tests for the opt-in segment duration control feature.

Run with:
    cd filmer && python -m pytest tests/test_segment_duration.py -v
"""

import pytest
from src.core.segment_duration import (
    DURATION_MIN,
    DURATION_MAX,
    VALID_MODES,
    SegmentDurationConfig,
    apply_segment_durations,
    _clamp,
    from_project_options,
)
from src.contracts.models.timeline import Segment, TimelineOptions


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_segments(starts, durations=2.0):
    """Create a list of Segment objects with given start times."""
    return [Segment(start=s, end=s + durations) for s in starts]


SUBTLE_ENTRIES = {
    0.0:   (2.0,  "Hello world"),
    10.0:  (1.5,  "Second line"),
    20.0:  (5.0,  "Third longer sentence"),
    30.0:  (1.0,  "Short"),
    40.0:  (9.0,  "Very long subtitle text here"),
}


# ---------------------------------------------------------------------------
# _clamp
# ---------------------------------------------------------------------------

class TestClamp:
    def test_below_min(self):
        assert _clamp(1.0) == DURATION_MIN

    def test_above_max(self):
        assert _clamp(10.0) == DURATION_MAX

    def test_in_range(self):
        assert _clamp(5.0) == 5.0

    def test_exact_bounds(self):
        assert _clamp(DURATION_MIN) == DURATION_MIN
        assert _clamp(DURATION_MAX) == DURATION_MAX


# ---------------------------------------------------------------------------
# SegmentDurationConfig
# ---------------------------------------------------------------------------

class TestConfig:
    def test_default_mode_none(self):
        cfg = SegmentDurationConfig()
        assert cfg.mode is None

    def test_invalid_mode_raises(self):
        with pytest.raises(ValueError, match="Invalid segment_duration_mode"):
            SegmentDurationConfig(mode="bogus")

    def test_fixed_duration_clamped(self):
        cfg = SegmentDurationConfig(mode="fixed", fixed_duration=1.0)
        assert cfg.fixed_duration == DURATION_MIN
        cfg2 = SegmentDurationConfig(mode="fixed", fixed_duration=10.0)
        assert cfg2.fixed_duration == DURATION_MAX


# ---------------------------------------------------------------------------
# from_project_options
# ---------------------------------------------------------------------------

class TestFromProjectOptions:
    def test_none_mode(self):
        assert from_project_options({}) is None
        assert from_project_options({"segment_duration_mode": None}) is None

    def test_valid_mode(self):
        cfg = from_project_options({"segment_duration_mode": "fixed"})
        assert cfg is not None
        assert cfg.mode == "fixed"

    def test_invalid_mode_returns_none(self):
        assert from_project_options({"segment_duration_mode": "bogus"}) is None

    def test_random_seed(self):
        cfg = from_project_options(
            {"segment_duration_mode": "random", "segment_duration_seed": 42}
        )
        assert cfg.random_seed == 42

    def test_agentic_params(self):
        cfg = from_project_options({
            "segment_duration_mode": "agentic_llm",
            "agentic_llm_base_url": "http://localhost:4000",
            "agentic_llm_api_key": "test-key",
            "agentic_llm_max_calls": 50,
        })
        assert cfg.agentic_llm_base_url == "http://localhost:4000"
        assert cfg.agentic_llm_max_calls == 50


# ---------------------------------------------------------------------------
# apply_segment_durations — fixed
# ---------------------------------------------------------------------------

class TestFixed:
    def test_all_segments_same_duration(self):
        segs = _make_segments([0, 10, 20])
        result = apply_segment_durations(segs, mode="fixed", config=SegmentDurationConfig(mode="fixed", fixed_duration=5.0))
        for seg in result:
            assert seg.end - seg.start == pytest.approx(5.0)

    def test_clamped(self):
        segs = _make_segments([0])
        result = apply_segment_durations(
            segs, mode="fixed",
            config=SegmentDurationConfig(mode="fixed", fixed_duration=10.0),
        )
        assert result[0].end - result[0].start == DURATION_MAX

    def test_original_not_mutated(self):
        segs = _make_segments([0])
        original_end = segs[0].end
        apply_segment_durations(segs, mode="fixed", config=SegmentDurationConfig(mode="fixed", fixed_duration=5.0))
        assert segs[0].end == original_end


# ---------------------------------------------------------------------------
# apply_segment_durations — random
# ---------------------------------------------------------------------------

class TestRandom:
    def test_all_in_range(self):
        segs = _make_segments([0, 10, 20, 30, 40])
        result = apply_segment_durations(
            segs, mode="random",
            config=SegmentDurationConfig(mode="random", random_seed=123),
        )
        for seg in result:
            dur = seg.end - seg.start
            assert DURATION_MIN <= dur <= DURATION_MAX

    def test_seed_reproducible(self):
        segs1 = _make_segments([0, 10, 20])
        segs2 = _make_segments([0, 10, 20])
        r1 = apply_segment_durations(segs1, mode="random", config=SegmentDurationConfig(mode="random", random_seed=99))
        r2 = apply_segment_durations(segs2, mode="random", config=SegmentDurationConfig(mode="random", random_seed=99))
        for a, b in zip(r1, r2):
            assert a.end == b.end

    def test_different_seeds_differ(self):
        segs1 = _make_segments(list(range(0, 100, 10)))
        segs2 = _make_segments(list(range(0, 100, 10)))
        r1 = apply_segment_durations(segs1, mode="random", config=SegmentDurationConfig(mode="random", random_seed=1))
        r2 = apply_segment_durations(segs2, mode="random", config=SegmentDurationConfig(mode="random", random_seed=2))
        # Extremely unlikely to be identical
        assert any(a.end != b.end for a, b in zip(r1, r2))


# ---------------------------------------------------------------------------
# apply_segment_durations — subtitle_sync
# ---------------------------------------------------------------------------

class TestSubtitleSync:
    def test_matches_subtitle_duration(self):
        segs = [Segment(start=k, end=v[0], score=0.8) for k, v in SUBTLE_ENTRIES.items()]
        result = apply_segment_durations(
            segs, mode="subtitle_sync",
            subtitle_entries_by_time=SUBTLE_ENTRIES,
        )
        for seg, (k, (v_end, _)) in zip(result, SUBTLE_ENTRIES.items()):
            expected = _clamp(v_end - k)
            assert seg.end - seg.start == pytest.approx(expected)

    def test_clamped_to_7(self):
        """Subtitle is 9 s → clamped to 7."""
        segs = [Segment(start=40.0, end=49.0)]
        result = apply_segment_durations(
            segs, mode="subtitle_sync",
            subtitle_entries_by_time={40.0: (49.0, "long")},
        )
        assert result[0].end - result[0].start == DURATION_MAX

    def test_clamped_to_3(self):
        """Subtitle is 1 s → clamped to 3."""
        segs = [Segment(start=30.0, end=31.0)]
        result = apply_segment_durations(
            segs, mode="subtitle_sync",
            subtitle_entries_by_time={30.0: (31.0, "short")},
        )
        assert result[0].end - result[0].start == DURATION_MIN

    def test_no_lookup_uses_segment_own_times(self):
        segs = [Segment(start=0.0, end=2.0)]
        result = apply_segment_durations(segs, mode="subtitle_sync")
        # 2.0 s → clamped to 3.0
        assert result[0].end - result[0].start == DURATION_MIN


# ---------------------------------------------------------------------------
# apply_segment_durations — agentic_llm (fallback path, no API key)
# ---------------------------------------------------------------------------

class TestAgenticLLMFallback:
    def test_no_api_key_falls_back_to_subtitle_sync(self):
        """Without base_url/api_key, agentic_llm should fall back to subtitle_sync."""
        segs = [Segment(start=k, end=v[0], score=0.8) for k, v in SUBTLE_ENTRIES.items()]
        result = apply_segment_durations(
            segs, mode="agentic_llm",
            subtitle_entries_by_time=SUBTLE_ENTRIES,
            config=SegmentDurationConfig(
                mode="agentic_llm",
                agentic_llm_base_url=None,  # no URL → immediate fallback
                agentic_llm_api_key=None,
            ),
        )
        for seg, (k, (v_end, _)) in zip(result, SUBTLE_ENTRIES.items()):
            expected = _clamp(v_end - k)
            assert seg.end - seg.start == pytest.approx(expected)

    def test_max_calls_respected(self):
        """With max_calls=1, only the first segment should get an LLM call
        (which fails → fallback); the rest also fallback."""
        segs = _make_segments([0, 10, 20, 30])
        result = apply_segment_durations(
            segs, mode="agentic_llm",
            config=SegmentDurationConfig(
                mode="agentic_llm",
                agentic_llm_base_url=None,
                agentic_llm_max_calls=1,
            ),
        )
        assert len(result) == 4
        for seg in result:
            assert DURATION_MIN <= seg.end - seg.start <= DURATION_MAX


# ---------------------------------------------------------------------------
# TimelineOptions integration
# ---------------------------------------------------------------------------

class TestTimelineOptions:
    def test_default_no_mode(self):
        opts = TimelineOptions()
        assert opts.segment_duration_mode is None

    def test_valid_modes(self):
        for mode in VALID_MODES:
            opts = TimelineOptions(segment_duration_mode=mode)
            assert opts.segment_duration_mode == mode

    def test_invalid_mode_rejected(self):
        with pytest.raises(Exception):
            TimelineOptions(segment_duration_mode="bogus")

    def test_fixed_bounds(self):
        with pytest.raises(Exception):
            TimelineOptions(segment_duration_fixed=1.0)  # < 3
        with pytest.raises(Exception):
            TimelineOptions(segment_duration_fixed=10.0)  # > 7


# ---------------------------------------------------------------------------
# Invalid mode in apply_segment_durations
# ---------------------------------------------------------------------------

class TestInvalidMode:
    def test_raises(self):
        segs = _make_segments([0])
        with pytest.raises(ValueError, match="Invalid mode"):
            apply_segment_durations(segs, mode="bogus")
