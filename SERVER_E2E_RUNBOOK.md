# filer — End-to-End Server Deployment Runbook

A single, self-contained bash script that performs the **full** deploy + verify
pipeline for the `filmer` repo on a Linux server. It auto-detects the
environment, degrades gracefully when a capability is missing, is idempotent,
and produces a structured JSON report you can paste back for the final
deployment report.

```
scripts/server_runbook_e2e.sh   ← the script
/tmp/filmer_e2e_report.json     ← machine-readable report (paste back)
/tmp/filmer_e2e_report.txt      ← human-readable report
/tmp/filmer_e2e_runbook.log     ← full stdout/stderr log
```

---

## 1. How to Use It

### 1.1 Prerequisites on the server

The script degrades gracefully, but for a **full** run you want:

| Tool          | Needed for              |
|---------------|-------------------------|
| `bash` 4+     | associative arrays      |
| `git`         | commit / merge / push   |
| `python3` + `pip3` | pytest + scenario harness |
| `docker` + `docker compose` | image build + deploy |
| `ffmpeg`      | real render (Step 6)    |
| `curl`        | Qdrant / API checks     |
| `nvidia-smi`  | GPU detection (optional) |

### 1.2 Steps

```bash
# 1. SSH into the server
ssh <user>@172.30.0.133

# 2. Clone (or copy) the filer repo
git clone <repo-url> filmer && cd filmer
#    …or copy the repo over, then: cd filmer

# 3. Set the env vars you need (see §2)
export LITELLM_API_KEY="***"
export QDRANT_URL="http://localhost:6333"        # optional, default shown
export QDRANT_API_KEY="***"                      # optional
export REAL_INPUT_DIR="./films/input/"            # optional, for real scenario

# 4. Make the script executable and run it
chmod +x scripts/server_runbook_e2e.sh
./scripts/server_runbook_e2e.sh

# 5. When it finishes, grab the report
cat /tmp/filmer_e2e_report.json
```

The script is **safe to re-run** — it is idempotent. Each phase guards its
optional steps so one failure never aborts the whole run.

---

## 2. Environment Variables

| Variable            | Required | Description                                              |
|---------------------|----------|----------------------------------------------------------|
| `LITELLM_API_KEY`   | No*      | LiteLLM gateway key. *Needed for live ASR health/model discovery. **Never printed** — only "set"/"not set". |
| `QDRANT_URL`        | No       | Qdrant server URL. Default `http://localhost:6333`.      |
| `QDRANT_API_KEY`    | No       | Qdrant API key (only if the server requires auth). **Never printed.** |
| `REAL_INPUT_DIR`    | No       | Directory containing real `movie.srt` / `narration.srt` / `movie.mp4`. Default `./films/input/`. Used by PHASE 6. |

> **Security:** the script **never** prints raw API key values. Only
> "set" / "not set" or a masked form (first 3 + last 4 chars) is ever shown.

---

## 3. What It Does — Phase by Phase

| # | Phase | What it does | Degrades if… |
|---|-------|--------------|--------------|
| 0 | **Environment Auto-Detection** | Detects OS, kernel, python3/pip, git, docker (+ compose), ffmpeg, GPU (`nvidia-smi`), curl, jq. Confirms repo root (must contain `pyproject.toml` or `requirements.txt`). Detects `git remote -v` → `HAS_REMOTE`. Detects `LITELLM_API_KEY` / `QDRANT_API_KEY` set (never prints values). Pings `QDRANT_URL/healthz`. Finds chroma persist dir. Prints a summary table. | — (always runs) |
| 1 | **Security Audit (pre-commit gate)** | Greps the **entire repo** (excluding `.git`, `node_modules`, `__pycache__`, `*.mp4`, `*.m4a`, `offline-wheels/`) for raw secret patterns (`sk-…`, `ghp_…`, `AKIA…`, `xox…`, `AIza…`, `Bearer …`, `api_key='…'`). **If any hit: masks the secret, prints `⛔ KEY LEAK DETECTED`, and ABORTS (exit 1) — does NOT commit.** Also warns on staged files >50 MB. | — (always runs; aborts on leak) |
| 2 | **Git Commit + Push** | `git checkout stage` (create if missing) → `git add -A` → `git commit` (with `--allow-empty` for idempotency) → `git checkout main` → `git merge stage --no-ff`. If a remote exists → `git push origin main`. Records `commit_hash`, `branch`, `remote`, `push_status`, and `PRE_DEPLOY_HASH`. | git missing / not a repo → SKIP |
| 3 | **Docker Build + Deploy** | `docker build -t rag.ai.ismc.ir/filmer:2026.12.04 .` → tag `:latest` → best-effort `docker push` (warn + continue on failure) → `docker compose up -d` → wait 10 s → health-check `http://localhost:<port>/api/health` → print `docker ps`. | docker missing → SKIP (local python continues) |
| 4 | **Install Deps + pytest** | `pip install -e .` (or `-r requirements.txt`) → ensure `pytest` → `python -m pytest tests/ -v --tb=short` (teed to `/tmp/pytest_output.txt`) → parses PASSED/FAILED/ERROR/SKIPPED. | python3 missing → SKIP |
| 5 | **6-Step Synthetic Scenario** | `python scripts/run_test_scenario.py --project-id e2e_test_<ts>` (teed to `/tmp/scenario_synthetic.txt`). Captures per-step PASS/FAIL + final summary. On FAIL prints the failing step + last 20 lines. | python3 / script missing → SKIP |
| 6 | **Real 10-Min Scenario** | If `REAL_INPUT_DIR` (default `./films/input/`) contains `movie.srt` + `narration.srt` → runs the same harness with `--real-input`. Otherwise SKIPs with a hint to set `REAL_INPUT_DIR`. | no real files → SKIP |
| 7 | **Database Inventory + CRUD** | **ChromaDB:** opens each per-project persist dir, lists collections + counts. **Qdrant** (if reachable): `GET /collections`, then a full CRUD smoke test (create temp collection → upsert 1 point → inspect → delete). Writes inventories to `/tmp/filmer_chroma_inventory.json` + `/tmp/filmer_qdrant_inventory.json`. | chromadb / qdrant unavailable → notes it |
| 8 | **Web Service Job Management** | Hits the admin API (port 8000 or 8500): `/api/health`, `/api/config/asr` (keys masked by design), `/api/config/settings`, `/api/models/discovered`. Documents that job submission is via the pipeline scripts and the API is read-only management. | API not up → notes unreachable |
| 9 | **Collect Structured Output** | Writes `/tmp/filmer_e2e_report.json` (via a small python helper, all values passed as env vars — no nested-heredoc quoting) + `/tmp/filmer_e2e_report.txt` (full log). Lists every generated `.mp4`/`.json`/`.srt` file on the server. | python3 missing → minimal JSON fallback |

**Final summary** prints a per-phase PASS/SKIP/FAIL table and totals
(completed / skipped / failed).

---

## 4. What to Do With the Output

When the script finishes it prints:

```
📋 Machine-readable report : /tmp/filmer_e2e_report.json
📋 Human-readable report   : /tmp/filmer_e2e_report.txt
📋 Full runbook log        : /tmp/filmer_e2e_runbook.log
📎 Output files on server:
    /tmp/...
    /path/to/generated.mp4
    ...
```

**Paste the contents of `/tmp/filmer_e2e_report.json` back** to get the final
deployment report. The JSON contains:

- `environment` — all Phase 0 detections (OS, python, docker, GPU, secrets
  set/not-set, qdrant reachability).
- `phase_status` — PASS/SKIP/FAIL for each of the 10 phases.
- `security_audit` — pass/fail.
- `git` — `commit_hash`, `branch`, `remote`, `push_status`, `pre_deploy_hash`.
- `docker` — `build`, `image_tag`, `push`, `health_check`.
- `pytest` — `passed`, `failed`, `error`, `skipped`.
- `scenario_synthetic` / `scenario_real` — status.
- `databases` — chroma + qdrant collections & counts.
- `web_service` — health + job-management description.
- `output_files` — every generated file on the server.
- `summary` — completed / skipped / failed totals.

---

## 5. Rollback Procedure

If something goes wrong after deployment, roll back using the
`PRE_DEPLOY_HASH` recorded in the report (or in the final summary banner):

```bash
# 1. Stop the containers
docker compose down

# 2. Reset the working tree to the pre-deploy commit
git reset --hard <PRE_DEPLOY_HASH>

# 3. Force-push (only if you had pushed in PHASE 2)
git push --force-with-lease origin main
```

> The script **prints** these commands at the end but **never executes** them.

---

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `⛔ KEY LEAK DETECTED` (Phase 1) | A raw secret is in a tracked file | Remove/move the secret to an env var or `.env` (git-ignored), `git add` the fix, re-run. |
| Phase 3 SKIP | docker not installed / not in PATH | Install docker + compose, or accept local-python-only mode. |
| Phase 4/5/6 SKIP | `python3` not found | Install python3 + pip3 (`sudo apt install python3 python3-pip`). |
| Phase 5 FAIL at Step 2 (index) | Embedding model download failed (no internet) | Use an offline model cache or pre-download `all-MiniLM-L6-v2`. |
| Phase 6 SKIP | `REAL_INPUT_DIR` has no `movie.srt`/`narration.srt` | Put the real SRTs (and `movie.mp4`) in the dir and re-run. |
| Phase 7 no chroma collections | No project has been indexed yet | Run PHASE 5 (synthetic) first — it creates the index. |
| Phase 8 API unreachable | Admin API not running / wrong port | The script tries 8000 then 8500. Start it with `python api/run_admin.py`. |
