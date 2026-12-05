# `test_data/` — Synthetic pipeline fixtures

This directory holds **synthetic, hand-authored subtitle fixtures** used by
`scripts/run_test_scenario.py` and the `tests/` suite so the full
index → search → timeline → render pipeline can be exercised **without** any
real film media, real narration audio, or a live ASR/vector-DB service.

These files are **not** real movie subtitles and **must not** be described or
labeled as "real" input. They exist purely to validate pipeline mechanics
(SRT well-formedness, embedding/index round-trips, semantic search ranking,
timeline duration truncation) end-to-end.

## Files

| File | Language | Duration | Entries | Purpose |
|------|----------|----------|---------|---------|
| `movie_en.srt` | English (LTR) | 600 s (10 min) | 200 (one per 3 s) | "Movie" corpus. A lighthouse-keeper story. Indexed in full by step 2. The last 10 lines deliberately echo earlier lines verbatim so semantic ranking has a non-trivial ordering to prove. |
| `movie_fa.srt` | Persian (RTL, UTF-8) | 600 s (10 min) | 200 (one per 3 s) | Same timecodes, same indices, same story as `movie_en.srt`, adapted to Persian. Used so the bilingual embedding test works (English vs. Persian query against a Persian index, and vice-versa). |
| `narration_fa.srt` | Persian (RTL, UTF-8) | 120 s (≤180 s) | 30 (one per 4 s) | "Narration" query corpus. Thematically overlaps the movie's lighthouse/keeper/sea/light imagery so the semantic search step returns meaningful top-3 matches. |

## Timing guarantees

- Every `movie_*.srt` entry is exactly `3000 ms`: entry *i* runs from
  `00:00:00,000 + (i-1)*3s` to `+ 3s`, ending precisely at `00:10:00,000`.
  All timecodes are strictly monotonic.
- `narration_fa.srt` is 30 × 4 s = **120 s**, comfortably under the
  default `max_duration` of **180 s**, and its last entry ends at
  `00:02:00,000`.

## Using `--real-input`

`scripts/run_test_scenario.py` runs on these synthetic fixtures **by default**
and prints a banner stating it is using **SYNTHETIC** data. To run the same
six steps against real media, pass `--real-input <dir>` where `<dir>` contains
real `movie.srt` (English), `movie_fa.srt` (Persian, same timing), and
`narration_fa.srt` (or `narration.srt`) files. When `--real-input` is set the
harness prints a **REAL input from \<dir\>** banner instead, and those files
are used in place of the fixtures above.

## Encoding

All files are plain text, UTF-8. The Persian files are RTL but carry no
directional override characters; any UTF-8-aware reader (including the
project's `src/utils/srt_parser.py`) reads them correctly.
