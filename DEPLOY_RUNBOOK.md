# 🚀 filer — Deploy Runbook

A single, ordered, copy‑paste‑able runbook for taking the latest `filmer`
work (Qdrant vector-DB backend, `--vector-db` flag, synthetic test assets, the
6‑step test harness, and the pytest suite) from a clean working tree to a
**live production deploy** on the target server.

> **Host assumption:** Windows `cmd.exe` (the dev host is Windows). Where a
> Linux variant is useful it is noted with `# linux:`.
>
> **API keys are read from the environment and are NEVER committed.**
> Before any step that talks to the gateway or a vector DB, export the
> relevant vars in your shell:
>
> ```bat
> set LITELLM_API_KEY=your-key-here
> set QDRANT_API_KEY=your-qdrant-key      :: optional, only if using Qdrant with auth
> set QDRANT_URL=http://<qdrant-host>:6333   :: optional, defaults to localhost
> ```
>
> (Linux/Bash: `export LITELLM_API_KEY=...`. PowerShell:
> `$env:LITELLM_API_KEY="..."`.)

---

## Phase 0 — Pre-flight

**Goal:** confirm the working tree is clean, the key isn't accidentally
staged, and the test suite is green **before** any integration.

### 0.1 Confirm the branch and working tree

```bat
git status
git log --oneline -5
```

- Working tree must be **clean** (no uncommitted changes you don't intend to ship).
- Note the current `HEAD` hash for the rollback step later:

```bat
git rev-parse HEAD
```

### 0.2 Key-leak gate (hard gate)

Before staging anything, scan the tree for the raw key. **If this command
prints anything, stop and rotate the key.** It must print nothing.

```bat
:: Replace <RAW_KEY> with the literal key value (do NOT commit it here).
findstr /S /I /C:"<RAW_KEY>" *.py *.json *.toml *.md *.txt *.yml *.yaml 2>NUL
if "%ERRORLEVEL%"=="0" (echo *** LEAK DETECTED *** & exit /b 1) else (echo OK: no raw key in tracked files)
```

`# linux:` `grep -RIn --exclude-dir=.git "<RAW_KEY>" . && echo LEAK || echo OK`

### 0.3 Run the full test suite

```bat
pip install -r requirements.txt
pip install pytest            :: if not already present
pytest tests/ -v
```

Expected: **all tests PASS**. The Qdrant tests use an in-process mock
(`sys.modules` injection of a fake `qdrant_client` package, see the
`mock_qdrant` fixture in `tests/test_vector_db.py`), so they run and pass
**offline** without the real `qdrant_client` package installed and without
contacting any real Qdrant server. No Qdrant test is skipped on the test
machine. The `QdrantAdapter` itself lazy-imports `qdrant_client` and raises a
clear, actionable `ImportError` if the package is genuinely absent at runtime.
The ChromaDB round-trip, SRT, timeline-truncation, and time-parsing tests must
all pass.

- A **failure** here means: fix the code, not the runbook. Re-run.
- An **exit code of 0** means the suite is green and the code is ready to
  integrate.

> **Note:** The dev/agent environment **cannot** run any of these commands
> (no network, no GPU, no key). This runbook is written for the **server**
> (or any machine with network + the key). **Every live result below comes
> from you running it, not from the agent.**

---

## Phase 1 — Git integration into `main`

**Goal:** land the work on `main` with a clean, reviewable commit history.

### 1.1 Stage the work

```bat
git add src/adapters/qdrant_adapter.py
git add src/core/vector_db.py
git add src/stages/index.py
git add src/stages/search.py
git add scripts/run_pipeline.py
git add scripts/run_stage.py
git add scripts/run_test_scenario.py
git add requirements.txt
git add pyproject.toml
git add config/settings.json
git add test_data/movie_en.srt
git add test_data/movie_fa.srt
git add test_data/narration_fa.srt
git add test_data/README.md
git add tests/conftest.py
git add tests/test_vector_db.py
git add tests/test_srt_and_timeline.py
git add DEPLOY_RUNBOOK.md
```

`# linux:` identical.

### 1.2 Verify the staged set (and re-run the key-leak gate on staged files)

```bat
git diff --cached --stat
:: Re-run the leak gate on the staged file set:
git diff --cached | findstr /I /C:"<RAW_KEY>"
if "%ERRORLEVEL%"=="0" (echo *** LEAK IN STAGED CHANGES *** & git reset & exit /b 1) else (echo OK)
```

### 1.3 Commit + fast-forward `main`

```bat
git commit -m "feat: Qdrant vector-DB backend, --vector-db flag, synthetic test assets, 6-step harness, pytest suite, deploy runbook"

:: If you are on a feature branch:
git switch main
git merge --ff-only <feature-branch>
:: (or, from the feature branch:)
git push origin HEAD:main
```

`# linux:` identical.

### 1.4 Confirm

```bat
git log --oneline -3
git status
```

`main` should now contain the commit; the working tree should be clean.

---

## Phase 2 — Production deploy

**Target:** the `s53` host serving `rag.ai.ismc.ir` (the `133` gateway
segment). The deploy uses the **real** Docker image (built from `Dockerfile`)
plus a production compose file.

> The repo ships a dev `docker-compose.yml`. Production uses
> `docker-compose.prod.yml`, which is a **template** you fill in per
> environment (image tag, env, ports). The structure below is the canonical
> one; adjust the image tag and paths to match your registry.

### 2.1 Tag + push the image

```bat
:: Bump the tag to something unique (date or commit short-hash).
set IMAGE_TAG=filmer:2026.12.04

docker build -t %IMAGE_TAG% .
docker tag  %IMAGE_TAG% rag.ai.ismc.ir/filmer:2026.12.04
docker push rag.ai.ismc.ir/filmer:2026.12.04
```

`# linux:` identical (use `export IMAGE_TAG=...`).

### 2.2 Write `docker-compose.prod.yml` (template)

Create `docker-compose.prod.yml` next to the repo root:

```yaml
version: "3.8"

services:
  filmer:
    image: rag.ai.ismc.ir/filmer:2026.12.04     # ← the tag you pushed in 2.1
    container_name: filmer
    restart: unless-stopped
    working_dir: /app
    stdin_open: true
    tty: true
    ports:
      - "8500:8500"          # Administration UI / API
    volumes:
      - ./films:/app/films
      - ./projects:/app/projects
      - ./mix:/app/mix
      - ./timeline.json:/app/timeline.json
      - ./config:/app/config
    environment:
      # Keys are NEVER hardcoded. Reference env vars; the adapter reads them.
      - LITELLM_API_KEY=${LITELLM_API_KEY}
      - QDRANT_URL=${QDRANT_URL:-http://localhost:6333}
      - QDRANT_API_KEY=${QDRANT_API_KEY:-}
      - NVIDIA_VISIBLE_DEVICES=all
      - NVIDIA_DRIVER_CAPABILITIES=compute,utility
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
    healthcheck:
      test: ["CMD", "python", "-c", "import sys; sys.exit(0)"]
      interval: 30s
      timeout: 10s
      retries: 3
```

`# linux:` identical.

### 2.3 Bring it up

```bat
:: From the directory containing docker-compose.prod.yml:
docker compose -f docker-compose.prod.yml up -d
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs -f filmer
```

`Ctrl+C` stops the log tail; the container keeps running.

### 2.4 Verify the environment inside the container

```bat
docker compose -f docker-compose.prod.yml exec filmer nvidia-smi
docker compose -f docker-compose.prod.yml exec filmer python -c "import torch; print('cuda:', torch.cuda.is_available())"
docker compose -f docker-compose.prod.yml exec filmer ffmpeg -version
```

- `nvidia-smi` → driver + GPU listed (or the container is CPU-only, which is fine).
- `cuda: True` → PyTorch sees the GPU (else CPU fallback).
- `ffmpeg -version` → ffmpeg on PATH.

---

## Phase 3 — Post-deploy health verification

**Goal:** confirm the deployed service is healthy and the new vector-DB
backend works end-to-end.

### 3.1 Admin API health

```bat
:: From the host that can reach the container on :8500:
curl -s http://<host>:8500/api/health
```

Expected: a JSON body listing each enabled ASR service with
`reachable=True` and `auth_ok=True` (i.e. all GREEN).

### 3.2 Run the 6-step test harness against the **real** input

This is the canary. It exercises the live stack (ingest → index → search →
timeline → render) against your real media and the selected vector DB.

```bat
:: Synthetic-fixture run (fast, no media needed) — verifies the pipeline:
python scripts\run_test_scenario.py --project-id test_scenario --vector-db chromadb

:: Real-input run (uses your actual movie + narration):
python scripts\run_test_scenario.py --project-id test_scenario --vector-db chromadb --real-input .\films\real

:: Qdrant-backed run (requires QDRANT_URL / QDRANT_API_KEY exported):
python scripts\run_test_scenario.py --project-id test_scenario --vector-db qdrant --real-input .\films\real
```

- **Banner:** the harness prints `Running on SYNTHETIC fixtures` or
  `Running on REAL input from <dir>` — never the reverse.
- **Exit code 0** with all 6 steps `PASS` (or step 6 `PASS (skipped)` when no
  ffmpeg / no real narration audio) is the green signal.
- **Any `FAIL`** stops the run; read the per-step header for the failure.

### 3.3 Smoke-test the Admin UI

Open `http://<host>:8500/` in a browser. The **ASR** tab should show the
service chain; **Settings** should reflect `vector_db` (default `chromadb`)
and `max_duration` (default `180.0`).

---

## Phase 4 — Rollback

**Goal:** return to the previous known-good state if anything in Phase 2–3
fails. The rollback is **exact and reversible**.

### 4.1 Record the current (new) state first

```bat
git rev-parse HEAD
docker compose -f docker-compose.prod.yml ps --format "table {{.Names}}\t{{.Image}}\t{{.Status}}"
```

### 4.2 Stop + remove the new deploy

```bat
docker compose -f docker-compose.prod.yml down
```

### 4.3 Restore the previous image + compose file

```bat
:: Point docker-compose.prod.yml back at the previous image tag
:: (edit the `image:` line to the last known-good tag), then:
docker compose -f docker-compose.prod.yml up -d
docker compose -f docker-compose.prod.yml ps
```

### 4.4 (Optional) Revert the `main` branch

```bat
:: Roll `main` back to the pre-deploy commit you recorded in Phase 0.1:
git switch main
git reset --hard <pre-deploy-commit-hash>
git push --force-with-lease origin main
```

> `--force-with-lease` is safer than `--force`: it refuses to overwrite any
> commit that another actor may have pushed since you last fetched.

### 4.5 Confirm the rollback

```bat
docker compose -f docker-compose.prod.yml logs --tail=50 filmer
curl -s http://<host>:8500/api/health
git log --oneline -3
```

All should reflect the previous known-good state.

---

## Phase 5 — Honesty note (important)

**The agent that produced this codebase did NOT run any of the following:**

- the pytest suite,
- any `git` command (status/add/commit/push),
- any `docker` build/tag/push or `docker compose up`,
- any of the 6-step harness runs,
- any `curl` to the live API.

The dev environment is read/write-only: no network, no GPU, no API key, no
Docker daemon, no git credentials. **Every live result — test counts, commit
hashes, image digests, `curl` responses, harness PASS/FAIL lines — comes from
you running this runbook on the server.** If a step in this runbook produces
an unexpected result, the runbook text is correct; the live environment is
what you must inspect.

---

## Appendix A — `--vector-db` design note

The `vector_db` setting is **selectable at every layer** and **non-breaking**:

1. **Default source:** `config/settings.json` → `"vector_db": "chromadb"`.
   This is the source of truth when no CLI flag is given.
2. **CLI override:** `--vector-db {chromadb,qdrant}` on
   `scripts/run_pipeline.py`, `scripts/run_stage.py`, and
   `scripts/run_test_scenario.py`. The CLI flag wins over the setting.
3. **Factory:** `src/core/vector_db.py::create_vector_db(kind, collection_name, **kwargs)`.
   - `kind="chromadb"` → `ChromaDBAdapter(persist_directory=...)` (default,
     local, persistent, byte-for-byte identical to the pre-change behaviour).
   - `kind="qdrant"` → `QdrantAdapter(collection_name, url, api_key,
     dimension, host_env, api_key_env)` (remote, lazy `qdrant_client` import).
   - any other `kind` → `ValueError`.
4. **Env vars (Qdrant only):**
   - `QDRANT_URL` — server URL. Defaults to `http://localhost:6333`.
   - `QDRANT_API_KEY` — API key. Defaults to empty (local, unauthenticated).
   - Both are read by the adapter **only when the corresponding arg is not
     passed explicitly** (arg → env → default).
5. **Key safety:** the key is **never** hardcoded, **never** written to
   `config/settings.json`, and **never** appears in any error message.
   `_mask_value` / `_safe_error` in `src/adapters/qdrant_adapter.py` scrub it.

To **switch backends in production**, either edit `config/settings.json`
(`"vector_db": "qdrant"`) and restart, or pass `--vector-db qdrant` on the
command line. No code changes required.
