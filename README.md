# Filmer - AI-Assisted Movie Critique Video Generation

A production-ready system for generating movie critique videos using semantic search to match narration with video segments.

## Architecture

The system follows a **stage-based pipeline architecture** with clear separation of concerns:

- **Domain Logic** (`src/core/`): Business rules without external dependencies
- **Infrastructure** (`src/adapters/`): External service adapters (ChromaDB, FFmpeg, Embedding models)
- **Orchestration** (`src/stages/`): Pipeline stages implementing BaseStage interface
- **Contracts** (`src/contracts/`): Shared schemas and data models

## Module Map

### `src/core/` (domain logic)
- [`src/core/timeline_builder.py`](src/core/timeline_builder.py) — `build_timeline`, `build_timeline_for_narration_intervals`, `save_timeline_json(timeline, path, minimal=False)`. **Producers** of `timeline.json`. `minimal=True` writes only `input, narration, output, segments[].{start,end}`; `minimal=False` (default) writes the full model dump.
- `src/core/matching.py` — upstream matching helper used by the timeline generators (not by render).
- `src/core/filtering.py` — upstream filtering helper used by the timeline generators (not by render).

### `src/adapters/` (infrastructure)
- `src/adapters/ffmpeg_adapter.py` — `FFmpegAdapter`. The **only** FFmpeg implementation. `__init__(ffmpeg_path=None)` defaults to system PATH (`"ffmpeg"`); `check_ffmpeg_available()` runs `ffmpeg -version` (5 s timeout); `cut_and_concat_video(timeline, overwrite=True)` is the core render.
- `src/adapters/chromadb_adapter.py` — ChromaDB vector store adapter.
- `src/adapters/embedding_adapter.py` — Embedding model adapter.

### `src/stages/` (orchestration)
- `src/stages/base.py` — `BaseStage` (abstract `run`/`load_input`/`save_output`/`validate`), `get_project_path`, `get_outputs_path`, `StageExecutionError`.
- `src/stages/render.py` — `RenderStage(BaseStage)`. The **only** file implementing the Render stage. `run(project_id, config)` loads `outputs/timeline.json`, validates via `Timeline(**data)`, instantiates `FFmpegAdapter`, checks availability, calls `cut_and_concat_video(timeline, overwrite=True)`, and returns `{"status","output_file","segments_processed"}`. `load_input` reads exactly `projects/<project_id>/outputs/timeline.json`; `save_output` writes `projects/<id>/outputs/outputs/render_output.json`.
- `src/stages/timeline.py` — `TimelineStage` (full generator; reads search+ingest outputs + narration SRT; uses `build_timeline_for_narration_intervals(interval_seconds=4.0, min_time_gap=30.0)`; saves FULL format to `outputs/timeline.json`).
- `src/stages/timeline_mvp.py` — `TimelineStageMVP` (standalone; can use mock segments; saves FULL to `outputs/timeline.json` **and** a MINIMAL copy to the project root for the legacy cutter).

### `src/contracts/` (contracts)
- `src/contracts/models/timeline.py` — Pydantic models `Timeline`, `Segment`, `Transitions`, `SegmentOverlay`, `CTAInsert`, `NarrationAlignment`, `SpoilerRisk`, `GlobalOverlay`, `TimelineOptions`, `TimelineMetadata`. **Enforced at render time** by `Timeline(**data)`.
- `src/contracts/schemas/timeline.schema.json` — reference JSON-Schema (contract mirror; **not** re-validated at render time).

### Render dependency chain

```
RenderStage (src/stages/render.py)
  → Timeline model (src/contracts/models/timeline.py)   [Pydantic validation at render time]
  → FFmpegAdapter (src/adapters/ffmpeg_adapter.py)
  → FFmpeg binary (system PATH by default)
```

### CLI entry points
- `scripts/run_pipeline.py` — full pipeline: ingest → index → search → timeline → render (supports `--skip-render`).
- `scripts/run_stage.py` — single stage; special-cases `render` to pass `ffmpeg_path` to the adapter.

Both import `from src.stages.render import RenderStage`. The `api/` layer does **not** reference render/FFmpeg.

## Quick Start

### Installation

```bash
pip install -r requirements.txt
```

### Basic Usage

1. **Create a project workspace:**
   ```bash
   mkdir -p projects/{project_id}/data
   ```

2. **Add your files:**
   - `projects/{project_id}/data/movie.srt` - Movie subtitles
   - `projects/{project_id}/data/narration.srt` - Narration subtitles
   - `projects/{project_id}/data/narration.m4a` - Narration audio (optional)
   - `projects/{project_id}/data/movie.mp4` - Reference video (optional)

3. **Create project config:**
   ```bash
   mkdir -p projects/{project_id}/configs
   ```
   Create `projects/{project_id}/configs/project.json`:
   ```json
   {
     "movie_id": "tt0133093",
     "options": {
       "similarity_threshold": 0.75,
       "min_segment_length": 3.0,
       "preset": "standard"
     }
   }
   ```

4. **Run the pipeline:**
   ```bash
   python scripts/run_pipeline.py --project-id tt0133093
   ```

### Running Individual Stages

```bash
# Run ingest stage
python scripts/run_stage.py ingest --project-id tt0133093

# Run index stage
python scripts/run_stage.py index --project-id tt0133093

# Run search stage
python scripts/run_stage.py search --project-id tt0133093

# Run timeline stage
python scripts/run_stage.py timeline --project-id tt0133093

# Run render stage
python scripts/run_stage.py render --project-id tt0133093 --ffmpeg-path "C:/path/to/ffmpeg.exe"
```

## Pipeline Stages

1. **Ingest**: Validates and locates project files
2. **Index**: Chunks and indexes movie subtitles in ChromaDB
3. **Search**: Semantic search for narration in movie subtitles
4. **Timeline**: Generates timeline JSON from search matches
5. **Render**: Renders final video using FFmpeg

## Render Stage (FFmpeg Adapter)

The **canonical renderer** in the current pipeline is `src/stages/render.py` → `src/adapters/ffmpeg_adapter.py`. The dependency chain is:

```
RenderStage (src/stages/render.py)
  → Timeline model (src/contracts/models/timeline.py)   [Pydantic validation]
  → FFmpegAdapter (src/adapters/ffmpeg_adapter.py)
  → FFmpeg binary (system PATH by default)
```

### How the Render stage works

`RenderStage.run(project_id, config)` performs the following steps in order:

1. **Load** — reads `projects/<project_id>/outputs/timeline.json` (via `BaseStage.get_outputs_path`), plain `json.load`.
2. **Validate** — instantiates `Timeline(**data)` against the Pydantic model. This enforces the contract at render time.
3. **FFmpeg availability check** — `FFmpegAdapter.check_ffmpeg_available()` runs `ffmpeg -version` (5 s timeout).
4. **Cut & concat** — calls `FFmpegAdapter.cut_and_concat_video(timeline, overwrite=True)`.
5. **Report** — returns `{"status", "output_file", "segments_processed"}` and writes `projects/<id>/outputs/outputs/render_output.json`.

The FFmpeg binary is resolved from `FFmpegAdapter(ffmpeg_path=None)` → `self.ffmpeg_path = ffmpeg_path or "ffmpeg"` (system PATH). When run via `scripts/run_stage.py render`, the `--ffmpeg-path` argument is passed through to the adapter.

### The exact FFmpeg command

For each segment `i`, the adapter builds a trim filter:

```
[0:v]trim=start={start}:end={end},setpts=PTS-STARTPTS[v{i}]
```

All trim filters are joined with `;`, then a final concat filter:

```
[v0][v1]...[vN-1]concat=n={count}:v=1:a=0[outv]
```

The full command is:

```
ffmpeg -y|-n \
  -i {input} \
  -i {narration} \
  -filter_complex "{trim filters};[v0][v1]...[vN-1]concat=n=N:v=1:a=0[outv]" \
  -map "[outv]" \
  -map "1:a:0" \
  -c:v libx264 -preset veryfast -crf 18 \
  -c:a aac -shortest -movflags +faststart \
  {output}
```

(`-y` when `overwrite=True`, otherwise `-n`.)

### Key rendering semantics

- **`-map "[outv]"`** — output video is the trimmed + concatenated video stream.
- **`-map "1:a:0"`** — output audio is the **entire** narration audio (input 1, audio stream 0), mapped in full from `t=0`.
- **`concat=...:a=0`** — the **source video's own audio is discarded**; only the video is concatenated.
- **No per-segment audio re-alignment** — there is **no** `adelay`, `amix`, `apad`, or `atrim`. The narration is **not** offset to match each segment; it plays through continuously from the start.
- **Only length coupling is `-shortest`** — output ends when the shorter of (concatenated video) vs (narration audio) ends. `-movflags +faststart` places the moov atom at the front for streaming.
- **Design assumption** — total concatenated video duration is meant to roughly match narration length; `-shortest` trims the longer one.

### Schema fields that are parsed but NOT applied

The following fields exist in the timeline schema and are parsed by Pydantic, but are **NOT currently implemented/applied by the FFmpeg adapter**:

- `narration_alignment` (`offset`, `stretch`)
- `transitions`
- `overlays` / `global_overlays`
- `cta_insert`

The renderer currently uses only `input`, `narration`, `output`, and `segments[].start/.end`.

### Error handling

The adapter runs FFmpeg with `subprocess.run(..., check=False)`. If the return code is non-zero it raises `RuntimeError` with the stderr text; the Render stage wraps this into `StageExecutionError("FFmpeg rendering failed: ...")`.

---

## Legacy Support / cut_video.py status

`cut_video.py` (repo root) and `legacy/cut_video.py` are **functionally identical** standalone scripts: a single `main()`, a hardcoded Windows ffmpeg path (`C:\Program Files (x86)\FastPCTools\Fast Screen Recorder\ffmpeg.exe`), reading `timeline.json` from the current working directory, using only `input`, `narration`, `output`, and `segments[].start/.end`, with the same trim/concat filter graph and `subprocess.run(cmd, check=True)`.

**They are NOT invoked by the current pipeline.** Nothing under `src/` or `scripts/` imports or runs them. The only references are:

- a print hint in `scripts/run_timeline_mvp.py` telling the user to manually run `legacy/cut_video.py`, and
- the MVP's deliberate **minimal** root `timeline.json` written to feed that legacy cutter.

The **live/canonical renderer** is the `src/` pipeline (`src/stages/render.py` → `src/adapters/ffmpeg_adapter.py`). The algorithm (filter graph + command) is identical across all three implementations; the differences are only packaging, binary resolution, path resolution, and error handling.

You can still run the legacy cutter directly with a compatible `timeline.json`:

```bash
python legacy/cut_video.py
```

## Project Structure

```
projects/{project_id}/
  data/          # Input files
  index/         # ChromaDB index
  configs/       # Project configuration
  outputs/       # Generated files (timeline.json, final.mp4)
  logs/          # Stage execution logs
```

## Timeline JSON Format

The timeline JSON is validated at render time by the Pydantic `Timeline` model ([`src/contracts/models/timeline.py`](src/contracts/models/timeline.py)). A reference JSON-Schema mirror lives at `src/contracts/schemas/timeline.schema.json` (not re-validated at render time).

### Minimal vs full formats

- **MINIMAL** (root `timeline.json` written by `TimelineStageMVP`, read by the legacy `cut_video.py`): only `input`, `narration`, `output`, and `segments[].{start,end}`.
- **FULL** (`outputs/timeline.json` read by `RenderStage`): the full model dump.

`RenderStage` accepts both because all non-core fields are optional in the Pydantic model.

### Top-level fields

| Field | Required | Type | Consumed by renderer | Notes |
|---|---|---|---|---|
| `input` | **Required** | str | ✅ Yes | Source video path |
| `narration` | **Required** | str | ✅ Yes | Narration audio path |
| `output` | **Required** | str | ✅ Yes | Output video path |
| `segments` | **Required** | list[Segment] | ✅ Yes | See segment-level table below |
| `global_overlays` | Optional | list[GlobalOverlay] | ❌ No | Parsed, **not applied** by renderer |
| `metadata` | Optional | TimelineMetadata | ❌ No | Provenance only; not used by render |

### `segments[]` (Segment)

| Field | Required | Type | Consumed by renderer | Notes |
|---|---|---|---|---|
| `start` | **Required** | number (seconds) | ✅ Yes | Segment start in the source video |
| `end` | **Required** | number (seconds) | ✅ Yes | Segment end in the source video |
| `score` | Optional | number 0-1 | ❌ No | — |
| `priority` | Optional | int 1-10 | ❌ No | — |
| `weight` | Optional | number | ❌ No | — |
| `spoiler` | Optional | SpoilerRisk | ❌ No | — |
| `transitions` | Optional | Transitions | ❌ No | **Not implemented** in adapter |
| `overlays` | Optional | list[SegmentOverlay] | ❌ No | **Not implemented** in adapter |
| `cta_insert` | Optional | CTAInsert | ❌ No | **Not implemented** in adapter |
| `narration_alignment` | Optional | NarrationAlignment | ❌ No | **Not implemented** in adapter |

### Sub-objects (all optional, all NOT consumed by render)

| Object | Fields |
|---|---|
| `SpoilerRisk` | `risk` (number 0-1), `reason` (enum `plot_twist` \| `ending` \| `character_death` \| `none`), `confidence` (number 0-1) |
| `Transitions` | `before` / `after` (enum `cut` \| `fade` \| `dissolve` \| `wipe`), `duration` (number) |
| `SegmentOverlay` | `type` (enum `logo` \| `text` \| `watermark`), `start`, `end`, `position`, `file` |
| `CTAInsert` | `enabled` (bool), `text`, `link` |
| `NarrationAlignment` | `offset` (number, seconds), `stretch` (number) |
| `GlobalOverlay` | `type` (enum `logo` \| `text` \| `watermark`), `position` (enum `corners` \| `center`), `file`, `opacity` (0-1), `start_time`, `end_time` |
| `TimelineMetadata` | `project_id`, `movie_id`, `generated_at` (datetime), `version` (default `"1.0"`), `options` |
| `TimelineOptions` | `spoiler_safe_mode`, `spoiler_risk_threshold` (default 0.3), `max_duration`, `min_segment_length`, `similarity_threshold` |

### Example (minimal / legacy-compatible)

```json
{
  "input": "path/to/video.mp4",
  "narration": "path/to/narration.m4a",
  "output": "path/to/output.mp4",
  "segments": [
    { "start": 0.5, "end": 3.2, "score": 0.82 },
    { "start": 15.0, "end": 18.4, "score": 0.79 }
  ]
}
```

## Requirements

- Python 3.8+
- FFmpeg (for video rendering)
- ChromaDB (for vector search)
- sentence-transformers (for embeddings)

## License

[Your License Here]

