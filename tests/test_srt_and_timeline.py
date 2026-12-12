"""SRT round-trip, timeline truncation, and time-parsing tests.

All tests are deterministic and offline:
* ``test_srt_roundtrip`` writes a small SRT and parses it back, asserting the
  entry count, indices, times (to millisecond precision) and text survive.
* ``test_max_duration_truncation`` verifies that the cumulative segment
  duration is capped at ``max_duration`` and that the overflowing tail is
  dropped.
* ``test_hms_to_seconds`` verifies the gateway ``H:MM:S.mmm`` parser handles
  fractions, plain numbers, and rejects bad input.
"""

import pytest

from src.utils.srt_parser import SRTEntry, parse_srt_file
from src.utils.srt_writer import srt_timestamp, write_srt
from src.core.timeline_builder import _truncate_segments_to_max_duration
from src.contracts.models.timeline import Segment
from src.adapters.asr_adapter import _hms_to_seconds


# ──────────────────────────────────────────────────────────────────────────────
# SRT round-trip
# ──────────────────────────────────────────────────────────────────────────────

def test_srt_roundtrip(tmp_path):
    """write_srt → parse_srt_file must preserve count, order, times, text."""
    entries = [
        SRTEntry(1, 0.0, 3.0, "The lighthouse keeper tends the flame at dusk."),
        SRTEntry(2, 3.0, 6.0, "A ship guides itself by the steady beam."),
        SRTEntry(3, 6.0, 9.0, "The sea is calm beneath the grey horizon."),
        # A multi-second, non-trivial timestamp to exercise hours/minutes.
        SRTEntry(4, 3661.5, 3665.25, "Dawn breaks over the water."),
    ]

    out_path = tmp_path / "roundtrip.srt"
    write_srt(entries, out_path)
    assert out_path.exists()

    parsed = parse_srt_file(out_path)
    assert len(parsed) == len(entries)

    for original, back in zip(entries, parsed):
        # Indices are re-assigned 1..N by the writer, so they match here.
        assert back.index == original.index
        # Times survive to millisecond precision (SRT's resolution).
        assert back.start_time == pytest.approx(original.start_time, abs=0.0005)
        assert back.end_time == pytest.approx(original.end_time, abs=0.0005)
        assert back.text == original.text

    # The writer must emit well-formed SRT timestamps (HH:MM:SS,mmm).
    assert srt_timestamp(0.0) == "00:00:00,000"
    assert srt_timestamp(3.0) == "00:00:03,000"
    assert srt_timestamp(3661.5) == "01:01:01,500"

    # Duration / word_count helpers behave on the parsed entries.
    assert parsed[0].duration == pytest.approx(3.0)
    assert parsed[0].word_count == len("The lighthouse keeper tends the flame at dusk.".split())


# ──────────────────────────────────────────────────────────────────────────────
# Max-duration truncation
# ──────────────────────────────────────────────────────────────────────────────

def test_max_duration_truncation():
    """Segments accumulate until the next would exceed max_duration, then stop."""
    # Five 10-second segments → 50s total. Cap at 25s → keep exactly 2 (20s);
    # the third (would reach 30s) is dropped.
    segments = [
        Segment(start=0.0, end=10.0),
        Segment(start=10.0, end=20.0),
        Segment(start=20.0, end=30.0),
        Segment(start=30.0, end=40.0),
        Segment(start=40.0, end=50.0),
    ]

    truncated = _truncate_segments_to_max_duration(segments, max_duration=25.0)
    assert len(truncated) == 2
    total = sum(s.end - s.start for s in truncated)
    assert total <= 25.0
    assert total == pytest.approx(20.0)
    # The surviving segments are the first two, in order.
    assert [ (s.start, s.end) for s in truncated ] == [(0.0, 10.0), (10.0, 20.0)]

    # A cap that fits everything returns the full list.
    assert len(_truncate_segments_to_max_duration(segments, max_duration=50.0)) == 5

    # None / non-positive max_duration returns the list unchanged.
    assert len(_truncate_segments_to_max_duration(segments, max_duration=None)) == 5
    assert len(_truncate_segments_to_max_duration(segments, max_duration=0)) == 5

    # A very tight cap drops everything (first segment alone exceeds it).
    assert len(_truncate_segments_to_max_duration(segments, max_duration=5.0)) == 0


# ──────────────────────────────────────────────────────────────────────────────
# H:MM:S.mmm time parsing
# ──────────────────────────────────────────────────────────────────────────────

def test_hms_to_seconds():
    """The gateway time parser handles fractions, numbers, and bad input."""
    # Plain H:MM:S.mmm (the documented gateway format).
    assert _hms_to_seconds("0:00:3.480") == pytest.approx(3.48)
    # Hours + minutes + seconds.
    assert _hms_to_seconds("1:02:03.500") == pytest.approx(3600 + 123.5)
    # No fraction.
    assert _hms_to_seconds("0:01:30") == pytest.approx(90.0)
    # Short fraction is right-padded to milliseconds: "48" -> 0.048.
    assert _hms_to_seconds("0:00:3.48") == pytest.approx(3.48)
    # Comma as the fraction separator.
    assert _hms_to_seconds("0:00:3,480") == pytest.approx(3.48)

    # Plain numbers (defensive fallback).
    assert _hms_to_seconds(3.5) == pytest.approx(3.5)
    assert _hms_to_seconds(4) == pytest.approx(4.0)
    assert _hms_to_seconds("3.5") == pytest.approx(3.5)

    # Invalid inputs must raise ValueError.
    with pytest.raises(ValueError):
        _hms_to_seconds(None)
    with pytest.raises(ValueError):
        _hms_to_seconds("")
    with pytest.raises(ValueError):
        _hms_to_seconds("not-a-time")
    with pytest.raises(ValueError):
        _hms_to_seconds(3 + 4j)  # non-numeric, non-string type
