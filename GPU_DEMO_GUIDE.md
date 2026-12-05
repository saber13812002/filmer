# GPU Demo Guide for `filmer`

This guide walks you through verifying GPU availability, building the Docker
image, and running the 5-step GPU demo on your machine.

> **CPU fallback is built in.** If no GPU is present, every stage that uses
> GPU (Whisper transcription, embedding index/search) automatically falls back
> to CPU. The pipeline still works end-to-end — it just runs slower. You never
> have to do anything special to use a CPU-only machine.

---

## 1. Prerequisites

| Component | Required | Notes |
|---|---|---|
| Python 3.9+ | yes | 3.10/3.11 recommended |
| FFmpeg | yes | `winget install ffmpeg` / `brew install ffmpeg` / `apt install ffmpeg` |
| NVIDIA GPU + driver | optional | For GPU acceleration |
| NVIDIA Container Toolkit | optional | Only needed for `docker compose up` with GPU |
| Docker + Docker Compose | optional | For containerised runs |

---

## 2. GPU verification (run on the GPU server)

Run these from the repo root. **All of them are non-destructive** — they only
probe the system.

```bash
# 1) Is the GPU driver visible to the host?
nvidia-smi

# 2) Is the Docker engine + Compose available?
docker version
docker compose version

# 3) Can a CUDA container actually see the GPU? (requires NVIDIA Container Toolkit)
docker run --rm --gpus all nvidia/cuda:12.1.0-base-ubuntu22.04 nvidia-smi

# 4) Is torch built for CUDA?
python -c "import torch; print('cuda:', torch.cuda.is_available(), 'version:', torch.version.cuda)"

# 5) Is ffmpeg on PATH?
ffmpeg -version
```

**Expected PASS indicators:**

| Check | PASS when |
|---|---|
| `nvidia-smi` | exit code 0, prints GPU table |
| `docker run --rm --gpus all ...` | exit code 0, prints GPU table inside the container |
| `python -c "import torch; ..."` | `cuda: True` (and a CUDA version number) |
| `ffmpeg -version` | exit code 0, prints version banner |

> If `torch.cuda.is_available()` is `False` even though `nvidia-smi` works,
> your torch wheel is a CPU build. Upgrade it (see *CUDA torch* below).

### Installing a CUDA build of torch (host Python)

```bash
# For CUDA 12.1
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu121

# For CUDA 11.8
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu118
```

After installing, re-run check #4 to confirm `cuda: True`.

### faster-whisper (host Python)

```bash
pip install faster-whisper
```

`ctranslate2` is pulled in automatically as a dependency of `faster-whisper`.

---

## 3. Build & start the Docker container

From the repo root:

```bash
# Build the image (CUDA base) and start the service.
docker compose up --build -d

# Tail the logs (the container stays alive because of stdin_open/tty)
docker compose logs -f filmer
```

To run a one-off command inside the container:

```bash
docker compose run --rm filmer python scripts/run_stage.py --help
```

To run the full pipeline inside the container:

```bash
docker compose run --rm filmer python scripts/run_pipeline.py \
    --project-id demo_gpu \
    --device cuda \
    --stages ingest index search timeline render
```

---

## 4. Step-by-step demo

The demo uses project ID **`demo_gpu`**. The synthetic media is generated with
FFmpeg, so the demo is fully self-contained (no external video/audio files
required).

### 4.0. Generate synthetic demo media

```bash
python scripts/make_demo_media.py
```

**Expected PASS:**
- `films/input/movie.mp4` created, ~600 s, 1280x720, h264, ~tens of MB
- `films/narration/narration.m4a` created, ~180 s, aac, ~1–2 MB
- Each file prints `PASS` with its size in MB.

### 4.1. Create the demo project

```bash
python scripts/create_project.py \
    --project-id demo_gpu \
    --movie-duration 600 \
    --movie-language en \
    --movie-srt films/input/3034981-0-FoxandHareSavetheForest-1080.srt \
    --narration-srt films/narration/imdb123123.srt \
    --movie-video films/input/movie.mp4 \
    --similarity-threshold 0.75 \
    --copyright-min-gap 30.0 \
    --max-duration 180
```

**Expected PASS:**
- `projects/demo_gpu/data/movie.srt`, `projects/demo_gpu/data/narration.srt`
  (copy of `imdb123123.srt`), `projects/demo_gpu/data/movie.mp4` exist.
- `projects/demo_gpu/configs/project.json` written with
  `options.max_duration = 180`.

### 4.2. Run the 5-step GPU demo

```bash
python scripts/run_demo_gpu.py \
    --project-id demo_gpu \
    --language fa \
    --device cuda \
    --srt-offset 1.0 \
    --max-duration 180
```

> Use `--device auto` (default) to let the harness auto-detect, or
> `--device cpu` to force CPU even if a GPU is present.

The harness prints, for each step, a header, the command/args used, the
output file path(s), elapsed time, and a `PASS`/`FAIL` status. It **stops on
the first failing step** unless you pass `--only <n>` to re-run a single step
after fixing the problem.

### 4.2.1. Per-step expected PASS checks

| Step | What it does | PASS when |
|---|---|---|
| **0 – Pre-flight** | `nvidia-smi`, `torch.cuda.is_available()`, `ffmpeg -version` | All three probes succeed (GPU absence is reported but does **not** fail the demo) |
| **1 – Transcribe** | faster-whisper on `films/narration/narration.m4a` → `projects/demo_gpu/data/narration.srt` | SRT exists and has ≥ 1 entry; prints first 3 entries + entry count + device used |
| **2 – Ingest** | `IngestStage` validates `projects/demo_gpu/data/` | `ingest_output.json` exists and `validated == true`; prints the 4 validated paths |
| **3 – Index** | `IndexStage` embeds movie SRT chunks (device from `--device`) | `index_output.json` exists and `chunks_indexed > 0`; prints chunk count + device |
| **4 – Search + Timeline** | `SearchStage` then `TimelineStage` | `search_output.json` + `timeline.json` exist; prints top-3 candidates for a few narration chunks; `timeline.json` total duration ≤ 180 s; `alternative.json` exists and has entries |
| **5 – Render** | `RenderStage` (FFmpeg cut + concat + narration) | Output video exists and is non-zero; prints path + size + (best-effort) ffprobe duration |

### 4.2.2. Re-running a single step (after a fix)

```bash
# e.g. only re-run the index step (step 3)
python scripts/run_demo_gpu.py --only 3 --project-id demo_gpu --device cuda
```

### 4.2.3. Skipping pre-flight (on a known-good box)

```bash
python scripts/run_demo_gpu.py --project-id demo_gpu --skip-preflight
```

---

## 5. CPU fallback

If no GPU is present (or `--device cpu` is passed):

- `EmbeddingAdapter` auto-detects CUDA and falls back to CPU with a logged
  warning.
- `TranscribeStage` (faster-whisper) tries `cuda/float16`; on failure it
  retries with `cpu/int8` and logs the fallback.
- The demo harness still runs all 5 steps and reports PASS/FAIL normally —
  it just takes longer.

```bash
# Explicit CPU run (useful for CI or for debugging without a GPU)
python scripts/run_demo_gpu.py --project-id demo_gpu --device cpu
```

---

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `nvidia-smi: command not found` | No NVIDIA driver installed on host | Install the [NVIDIA driver](https://www.nvidia.com/drivers). |
| `docker run --gpus all ...` fails with `could not select device driver "nvidia"` | NVIDIA Container Toolkit not installed | Install it per the [NVIDIA docs](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), then restart Docker. |
| `torch.cuda.is_available()` is `False` even with a GPU | torch was installed from PyPI (CPU wheel) | Reinstall with the CUDA index URL (see *CUDA torch* above). |
| `CUDA driver mismatch` / `cudart` errors | torch CUDA version ≠ driver CUDA version | Match the torch build (cu118 / cu121) to the driver's supported CUDA. Run `nvidia-smi` to see the max CUDA the driver supports. |
| `faster-whisper model download fails` | No network / proxy / HuggingFace blocked | Pre-download the model with `huggingface-cli download Systran/faster-whisper-base --local-dir ~/.cache/huggingface/hub/...` or set `HF_HOME` to a local dir with the model. |
| `FFmpeg is not available` | ffmpeg not on PATH | Install ffmpeg (see *Prerequisites*) or pass `--ffmpeg /path/to/ffmpeg`. |
| `ChromaDB port / persist_directory` errors | Stale Chroma lock or DB file | Delete `projects/<id>/index/chroma` and re-run step 3. |
| Step 1 (transcribe) is very slow on CPU | `base` model on CPU with 180 s of audio | Use `--whisper-model tiny` or `small`, or run on GPU. |
| Step 5 (render) fails with ffmpeg filter error | Timeline has zero segments | Check step 4: if `search_output.json` has no matches, raise `--similarity-threshold` in the project config or lower `--copyright-min-gap`. |
| `timeline.json` total > `max_duration` | Max-duration enforcement not applied | Confirm `configs/project.json` has `options.max_duration` set (e.g. 180). Re-run step 4. |

---

## 7. What the demo produces

After a successful run, the following files exist under `projects/demo_gpu/`:

```
projects/demo_gpu/
├── configs/
│   └── project.json              # options.max_duration = 180
├── data/
│   ├── movie.srt                 # (shifted by --srt-offset)
│   ├── movie.mp4                 # 600 s synthetic video
│   ├── narration.srt             # Whisper transcription of narration.m4a
│   ├── narration.m4a             # 180 s synthetic audio (copied from films/)
│   └── ...
├── index/
│   ├── chroma/                   # ChromaDB persistence
│   └── embeddings_cache/         # pickle cache for embeddings
└── outputs/
    ├── transcribe_output.json    # step 1
    ├── ingest_output.json        # step 2
    ├── index_output.json         # step 3
    ├── search_output.json        # step 4 (top-3 matches per chunk)
    ├── timeline.json             # step 4 (segments, total ≤ 180 s)
    ├── alternative.json          # step 4 (rank 1 & 2 candidates)
    ├── final.mp4                 # step 5 (rendered video)
    └── render_output.json        # step 5
```
