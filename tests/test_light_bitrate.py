"""Unit tests for ``light_bitrate_plan`` (the <20 MB review-file encoder plan).

Regression guard for the bitrate-unit bug: the pre-fix ``make_light``
computed the total budget in **bit/s** but passed it to ffmpeg as if it were
**kbit/s** - a 1000x bitrate - producing 400+ MB "light" files (old log:
``budget=162894kbps v=154716k @ 240p`` for a 1004 s video).

The fix computes ``cap_mb * 1048576 * 8 / dur / 1000`` so the value really is
kbit/s.  These tests pin that calculation for long, medium and very-short
durations, the 240p/180p step-down, and the 30 kbps floor.
"""

import pytest

from src.pipeline import light_bitrate_plan


def test_long_video_plan_is_real_kbps():
    """A 19.5 MB cap over ~1004 s must be ~163 kbps total, NOT 163 Mbps."""
    vbit, height, total = light_bitrate_plan(19.5, 1004.2)
    # 19.5 MiB = 163,577,856 bit; over 1004.2 s = 162,894 bit/s
    # = 162.9 kbit/s -> int 162.
    assert total == 162
    assert vbit == 122  # int((162.894 - 32 - 2) * 0.95)
    assert height == 240
    # Regression: the buggy code returned ~154,716 here (bit/s as kbps).
    assert vbit < 200


def test_medium_video_plan():
    vbit, height, total = light_bitrate_plan(19.5, 100.0)
    assert total == 1635  # 163,577,856 / 100 / 1000 = 1635.78 kbps
    assert vbit == 1521   # int((1635.78 - 34) * 0.95)
    assert height == 240


def test_plan_scales_with_cap_and_duration():
    # Double the cap -> roughly double the total budget.
    _, _, total_small = light_bitrate_plan(9.75, 1004.2)
    _, _, total_big = light_bitrate_plan(19.5, 1004.2)
    assert total_big == pytest.approx(2 * total_small, rel=0.02)
    # Double the duration -> roughly half the total budget.
    _, _, total_short = light_bitrate_plan(19.5, 502.1)
    _, _, total_long = light_bitrate_plan(19.5, 1004.2)
    assert total_long == pytest.approx(0.5 * total_short, rel=0.02)


def test_tiny_budget_hits_30kbps_floor_and_180p():
    vbit, height, total = light_bitrate_plan(0.5, 100.0)
    assert total == 41  # 41.94 kbps total
    assert vbit == 30   # floored at 30 kbps
    assert height == 180  # vbit < 45 -> step down


def test_video_budget_excludes_audio_and_overhead():
    vbit, _, total = light_bitrate_plan(19.5, 1004.2, audio_kbps=32)
    # video = (total - audio - 2) * 0.95, always below the total budget.
    assert vbit < total
    assert vbit <= total - 32
