================================================================
FILMER — SEGMENT DURATION CONTROL: IMPLEMENTATION REPORT
================================================================

DATE: 2026-12-08
SCOPE: Opt-in segment duration control (3-7s) with 4 modes

----------------------------------------------------------------
NEW FILES
----------------------------------------------------------------
1. src/core/segment_duration.py  (NEW, 427 lines)
   - Isolated module for duration control logic
   - SegmentDurationConfig dataclass
   - apply_segment_durations() public API
   - 4 modes: fixed, random, subtitle_sync, agentic_llm
   - Agentic LLM with fallback, max_calls limit, timeout
   - All durations clamped to [3.0, 7.0] seconds

2. tests/test_segment_duration.py  (NEW, 280 lines)
   - 29 unit tests covering all modes, clamping, edge cases
   - All 29 tests PASS

3. run_10min_scenario.py  (NEW, 241 lines)
   - Scenario runner for first 10 minutes of narration
   - Compares baseline + 3 offline modes

4. generate_review_report.py  (NEW, 180 lines)
   - Generates human_review_report.txt with EN/FA text

5. debug_duration.py  (NEW, 82 lines)
   - Debug utility for testing duration modes

----------------------------------------------------------------
MODIFIED FILES
----------------------------------------------------------------
6. src/contracts/models/timeline.py  (110→146 lines)
   - Added to TimelineOptions:
     * segment_duration_mode: Optional[Literal["fixed","random","subtitle_sync","agentic_llm"]] = None
     * segment_duration_fixed: float = 5.0 (ge=3, le=7)
     * segment_duration_seed: Optional[int]
     * agentic_llm_model, agentic_llm_base_url, agentic_llm_api_key
     * agentic_llm_max_calls, agentic_llm_timeout, agentic_llm_max_tokens
   - Default: None (backward compatible)

7. src/contracts/models/project.py  (71→115 lines)
   - Added same fields to ProjectOptions
   - Added ignore_threshold and copyright_min_gap fields

8. src/core/timeline_builder.py  (280→336 lines)
   - Added _apply_duration_mode() helper
   - Called in build_timeline() and build_timeline_for_narration_intervals()
   - Only when options.segment_duration_mode is not None
   - Default behavior unchanged

9. src/stages/timeline.py  (205→207 lines)
   - Passes through all new duration options from project config
   - Added ignore_threshold support

10. config/settings.json  (updated)
    - Documents new segment duration settings
    - All new fields default to null/off

----------------------------------------------------------------
BACKWARD COMPATIBILITY
----------------------------------------------------------------
- segment_duration_mode defaults to None → no duration override
- When None, the code path in timeline_builder is completely skipped
- Existing real_boom timeline verified unchanged: 101 segments, 179.8s
- All 29 new tests + 2 existing test files pass (3 pre-existing failures
  in test_vector_db.py are unrelated: missing chromadb, requests modules)

----------------------------------------------------------------
10-MINUTE SCENARIO RESULTS
----------------------------------------------------------------
Movie:     Here Comes the Boom (2012)
Narration: Why Kevin James's MMA movie (Persian, first 10 min)
Data:      104 narration entries, 312 search matches

Mode            Segments   Total    Avg Score   Dur Range
─────────────────────────────────────────────────────────────
baseline            104    179.4s    0.6383    1.00-4.25s
fixed(5s)            36    180.0s    0.6459    5.00-5.00s
random(seed=42)      36    174.7s    0.6459    3.03-6.89s
subtitle_sync        59    178.4s    0.6526    3.00-4.25s

Key observations:
- baseline: 104 short segments (1-4s), many under 3s
- fixed: 36 uniform 5s segments, hits max_duration=180s
- random: 36 varied segments (3-7s), seed=42 reproducible
- subtitle_sync: 59 segments, most at 3s floor, some natural 3-4s
- subtitle_sync has highest avg score (0.6526) because it
  preserves the natural subtitle timing

----------------------------------------------------------------
SERVER FILE PATHS
----------------------------------------------------------------
Project outputs:
  /app/projects/real_boom_10min/outputs/
    timeline.json              (main output, subtitle_sync mode)
    timeline_baseline.json     (default behavior, no duration control)
    timeline_fixed.json        (fixed 5s mode)
    timeline_random.json       (random mode, seed=42)
    timeline_subtitle_sync.json (subtitle_sync mode)
    duration_modes_report.json (comparison data, all 4 modes)
    human_review_report.txt    (detailed review with EN+FA text)

Source code (in container /app/):
  src/core/segment_duration.py       (NEW - duration control module)
  src/core/timeline_builder.py       (MODIFIED - applies duration mode)
  src/stages/timeline.py             (MODIFIED - passes options through)
  src/contracts/models/timeline.py   (MODIFIED - new TimelineOptions fields)
  src/contracts/models/project.py    (MODIFIED - new ProjectOptions fields)

Host source code:
  ~/saberprojects/filmer/src/core/segment_duration.py
  ~/saberprojects/filmer/src/core/timeline_builder.py
  ~/saberprojects/filmer/src/stages/timeline.py
  ~/saberprojects/filmer/src/contracts/models/timeline.py
  ~/saberprojects/filmer/src/contracts/models/project.py
  ~/saberprojects/filmer/config/settings.json

----------------------------------------------------------------
HOW TO USE
----------------------------------------------------------------
In your project's options (project.json or settings.json):

{
  "options": {
    "segment_duration_mode": "subtitle_sync",
    // or "fixed" with "segment_duration_fixed": 5.0
    // or "random" with "segment_duration_seed": 42
    // or "agentic_llm" with:
    // "agentic_llm_base_url": "http://...",
    // "agentic_llm_api_key": "sk-...",
    // "agentic_llm_max_calls": 200
  }
}

When segment_duration_mode is null/absent (default), behavior is
exactly as before — no duration override is applied.
