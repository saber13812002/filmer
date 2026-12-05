# 🚚 filer — Server Runbook

A single, ordered, copy‑paste‑able runbook for the **server** — the machine that
has the **API key + network + GPU + docker**. The dev environment could **not**
run any of these (no network, no GPU, no key). **Every live result in this
project (model list, GREEN/RED, real SRT, demo outputs, commit hash) comes from
you running this runbook on the server.**

> **Host assumption:** Windows `cmd.exe` (the dev host is Windows). Where a
> Linux variant is useful it is noted with `# linux:`.
>
> **API key is read from the environment and is NEVER committed.** Before any
> phase that talks to the gateway, export it once in your shell:
>
> ```bat
> set LITELLM_API_KEY=your-key-here
> ```
>
> (Linux/Bash: `export LITELLM_API_KEY=your-key-here`. PowerShell:
> `$env:LITELLM_API_KEY="your-key-here"`.)

---

## Phase 1 — Discover models, pin Whisper Persian 4, live Health Check

**Goal:** find the real model id for **Whisper Persian 4**, pin it as the backup
service, and confirm the gateway is GREEN.

### 1.1 Export the key

```bat
set LITELLM_API_KEY=your-key-here
```

### 1.2 Discover ASR models

```bat
python scripts\discover_asr_models.py
```

- Look for the line:
  `⭐ CANDIDATE for backup (Whisper Persian 4): <id>`
- **Pin that id** as the backup `model`. Either:
  - **(a) Manual:** edit `config/asr.json` → the `whisper-persian-4` service →
    set `"model": "<the exact id>"`.
  - **(b) UI:** open the Administration UI (Phase 3) → **ASR tab** →
    **Discover models** → copy the ⭐ candidate id into the backup `model`
    field → **Save**.

> If the candidate is **not** printed, the gateway may not expose a Persian‑4
> model under that name. Pick the most likely ASR id from the filtered list and
> use that; note it in the service `note` field.

### 1.3 Health check (per‑service GREEN/RED + real SRT test)

```bat
python scripts\health_check_asr.py
python scripts\health_check_asr.py --language en
python scripts\health_check_asr.py --language fr
python scripts\health_check_asr.py --language auto
```

**Reading the output:**

- **Step A (health):** one line per enabled service.
  - 🟢 `GREEN  OK    asr-ismc  reachable=True auth_ok=True models_found=N` → healthy.
  - 🔴 `RED    FAIL  whisper-persian-4  unreachable / auth failed (401)` → problem.
- **Step B (SRT test):** generates a ~5 s tone (via ffmpeg), transcribes it,
  writes an `.srt`, and re‑parses it to prove it is non‑empty and valid.
  - 🟢 `SRT OK` with the service name that served it (shows the failover path)
    + first 3 SRT lines + entry count + language.
  - 🔴 `SRT FAIL` + reason.
- **Exit code:** 0 if the **primary** (first enabled) service is GREEN, else 1.

> **If a step fails, fix only that module and re‑run just that command.**
> - RED `auth failed (401)` → wrong/missing key → re‑`set LITELLM_API_KEY`.
> - RED `unreachable` → wrong `base_url` / no network / gateway down.
> - SRT FAIL but health GREEN → check the `model` id is valid for transcription.

---

## Phase 2 — Bring up service + full demo (10‑min film / ≤3‑min narration)

**Goal:** build/run the service, verify GPU/ffmpeg, generate demo media, create
the project, and run the 5‑step GPU demo end‑to‑end.

### 2.1 Build + start the service (docker)

```bat
docker compose up --build -d
docker compose logs -f filmer
```

- `# linux:` identical (`docker compose up --build -d`).
- Press `Ctrl+C` in the logs to stop following (the container keeps running).

### 2.2 Verify the environment

```bat
nvidia-smi
python -c "import torch; print('cuda:', torch.cuda.is_available())"
ffmpeg -version
```

- `nvidia-smi` → driver present + GPU listed.
- `cuda: True` → PyTorch sees the GPU (if `False`, the demo falls back to CPU).
- `ffmpeg -version` → ffmpeg on PATH (needed for media generation + render).

### 2.3 Generate synthetic demo media

```bat
python scripts\make_demo_media.py
```

Creates (git‑ignored, large):
- `films/input/movie.mp4` — 600 s (10 min), 1280×720 test pattern + sine audio.
- `films/narration/narration.m4a` — 180 s (3 min) sine tone.

### 2.4 Create the project

```bat
python scripts\create_project.py --project-id demo_gpu --movie-duration 600 --movie-language en --movie-srt films\input\3034981-0-FoxandHareSavetheForest-1080.srt --narration-srt films\narration\imdb123123.srt --movie-video films\input\movie.mp4 --similarity-threshold 0.75 --copyright-min-gap 30.0 --max-duration 180
```

- Copies the SRTs (+ movie video) into `projects/demo_gpu/data/` and writes
  `projects/demo_gpu/config.json` (`ProjectConfig`).

### 2.5 Run the GPU demo (5 steps)

```bat
python scripts\run_demo_gpu.py --project-id demo_gpu --language fa --device cuda --srt-offset 1.0 --max-duration 180
```

### 2.6 Per‑step PASS/FAIL

The harness runs these steps and prints `✓ PASS` / `✗ FAIL` for each. It stops
at the first failure **unless** you re‑run a single step with `--only N`.

| Step | Name               | What it does / output file                              |
| ---- | ------------------ | -------------------------------------------------------- |
| 0    | Pre‑flight         | `nvidia-smi`, `torch.cuda`, `ffmpeg -version` (info only) |
| 1    | Transcribe         | faster‑whisper on `narration.m4a` → narration SRT        |
| 2    | Ingest             | validate project files under `projects/demo_gpu/`        |
| 3    | Index              | embed movie SRT chunks (GPU/CPU) → ChromaDB collection   |
| 4    | Search + Timeline  | top‑3 candidates → `timeline.json` + `alternative.json`  |
| 5    | Render             | ffmpeg cut & concat → `final.mp4` (≤ 180 s)              |

**Re‑run a single step after a fix:**

```bat
python scripts\run_demo_gpu.py --only 3 --srt-offset 1.0
python scripts\run_demo_gpu.py --only 5
```

> **If a step fails, fix only that module and re‑run just that command**
> (`--only N`). Common fixes: Step 3 slow → GPU not used (check `--device cuda`
> + `nvidia-smi`); Step 5 → `ffmpeg` missing or wrong cut timestamps.

---

## Phase 3 — Administration + green Health Check in the app

**Goal:** open the admin UI, manage the ASR failover chain + settings, and get a
**GREEN** health check inside the app.

### 3.1 Install the API deps (first time only)

```bat
pip install fastapi "uvicorn[standard]"
```

### 3.2 Run the admin UI

```bat
python api\run_admin.py --port 8500
```

```
→  http://127.0.0.1:8500/
```

Open **http://localhost:8500/** in a browser. The app boots **without** the key;
set `LITELLM_API_KEY` first so Health Check / Discover can go GREEN.

### 3.3 Tab 1 — ASR Services (failover chain)

- Each service row is editable: `name`, `base_url` (must include `/v1`),
  `model`, `default_language`, `timeout`, `enabled`, `note`.
- **↑ / ↓** reorder the failover chain (index 0 = primary).
- **＋ Add service** / **🗑 Remove** to change the chain size.
- **🔍 Discover models** → lists ASR‑relevant models (⭐ flags the Whisper
  Persian 4 candidate). Copy the id into the backup `model` field.
- **💾 Save ASR config** → `POST /api/config/asr` → atomically writes
  `config/asr.json`.
- The masked API‑key status (`API key: SET → sk-…cdef`) is shown at the top.
  **The key is read from the environment and masked — never shown in full.**

### 3.4 Tab 2 — Key Settings

- `embedding_model` (default `sentence-transformers/all-MiniLM-L6-v2`)
- `vector_db` (chromadb / qdrant)
- `srt_offset` (seconds, e.g. `1.0`)
- `max_duration` (seconds, e.g. `180`)
- `default_language` (fa/en/fr/de/auto)
- **💾 Save settings** → `POST /api/config/settings` → writes
  `config/settings.json`.

### 3.5 Tab 3 — Health Check

- **▶ Run Health Check** → `GET /api/health`.
- Each service renders as a card:
  - **GREEN** (green card, `✓ GREEN / OK`) + `reachable`, `models_found`, `detail`.
  - **RED** (red card, `✗ RED / FAIL`) + the `detail` error reason.
- Shows the masked API‑key status + generation timestamp.

> **Expect:** with the key set and the gateway up, both `asr-ismc` and
> `whisper-persian-4` should be GREEN once the backup `model` id is pinned.
> No key → RED with a "config error / API key not found" detail.

---

## Phase 4 — Final check, commit & push (SAFE git)

### 4.1 Sensitive‑file safety check (do this FIRST)

```bat
git status
git diff --stat
:: make sure NO key, NO large media, NO .env is about to be staged:
findstr /s /i /m "LITELLM_API_KEY sk-" *.json *.py *.md 2>nul
```

**Interpret the `findstr` result:**
- It should only match *references* to the **variable name** `LITELLM_API_KEY`
  (in docs, scripts, `config/asr.json`'s `api_key_env`, `api/app.py`).
- It must **NOT** match a real key value (something like `sk-abcdef…` being
  assigned/stored). If you see a literal key, **stop** — remove it, rotate it.

**Confirm the config files are safe:**
- `config/asr.json` → each service has only `"api_key_env": "LITELLM_API_KEY"`
  (the variable **name**), never the key.
- `config/settings.json` → only non‑secret defaults.
  Both are **intentionally tracked** (safe to commit).

**Confirm large media is NOT staged:**
- `films/input/movie.mp4`, `films/narration/narration.m4a`, any `*.mp4`/`*.m4a`,
  `final.mp4`, and `projects/*/index/chroma/` must be **ignored** (now in
  `.gitignore`). Verify with:

```bat
git check-ignore films\input\movie.mp4 films\narration\narration.m4a final.mp4
```

  (Each path should print itself → it is ignored.)

### 4.2 Commit & push

```bat
git add -A
git commit -m "feat(asr): multi-config ASR failover + admin UI + health check; docs + GPU demo"
git push origin <branch>
```

> ⚠️ **If there is no remote/branch configured, `git push` will fail.** In that
> case, **report that to me** (I will not invent a branch/remote). Check with:
> ```bat
> git remote -v
> git branch --show-current
> ```

### 4.3 Pre‑push checklist (tick each)

- [ ] `LITELLM_API_KEY` is **not** committed anywhere (findstr clean of values).
- [ ] `config/asr.json` / `config/settings.json` contain only `api_key_env`
      (variable name) — never the key.
- [ ] No large media (`movie.mp4`, `narration.m4a`, `final.mp4`) staged
      (`git check-ignore` prints each).
- [ ] No `.env` / `*.key` staged.
- [ ] `projects/*/index/chroma/` (vector DB) is ignored.
- [ ] `git diff --stat` looks like code/docs only (no multi‑MB binaries).

---

## Troubleshooting

| Symptom                                  | Likely cause                          | Fix |
| ---------------------------------------- | ------------------------------------- | --- |
| Health RED — `auth failed (401)`         | Key wrong/missing                     | Re‑`set LITELLM_API_KEY=…`; verify it's the key for that gateway |
| Health RED — `unreachable`               | Gateway down / wrong `base_url` / no network | Check `base_url` (must include `/v1`); test connectivity; try the public `https://ai.ismc.ir/api/v1` |
| Discovery returns no models              | No key, or model list shape differs   | Confirm key is set; check the gateway `/models` endpoint manually |
| Model download slow (Step 3 / embedding) | First run pulls `all-MiniLM-L6-v2`    | Let it finish once; it is cached afterwards (HF cache) |
| ChromaDB stale / corrupted index         | Leftover collection from an old run   | Delete `projects/<id>/index/chroma/` and re‑run Step 3 (`--only 3`) |
| `ffmpeg` missing (Step 5 / media)        | Not on PATH                           | Install ffmpeg and ensure it's on PATH; or pass `--ffmpeg <path>` |
| `cuda: False` / CUDA driver mismatch     | Driver vs. torch CUDA build mismatch  | Install a CUDA torch wheel matching the driver (see `requirements.txt` note) or run `--device cpu` |
| Admin UI "API not reachable"             | Server not running / wrong port       | Run `python api\run_admin.py --port 8500`; open `http://localhost:8500/` |

---

## Honesty note

**Nothing was executed from the dev environment.** The dev host is Windows with
no shell execution, no network, no GPU, and no API key. Therefore:

- The **model list**, the **Whisper Persian 4 id**, and the **⭐ candidate**
  come from *you* running `scripts\discover_asr_models.py` (Phase 1.2).
- The **GREEN/RED** health results come from *you* running
  `scripts\health_check_asr.py` (Phase 1.3) and the admin UI's Health Check tab
  (Phase 3.5).
- The **real SRT**, **demo outputs** (`timeline.json`, `alternative.json`,
  `final.mp4`) come from *you* running Phase 2.
- The **commit hash** comes from *you* running Phase 4.

Everything in the repo (the admin UI, the API, the config files, this runbook)
is built and ready; the live results are produced by running this runbook on the
server.
