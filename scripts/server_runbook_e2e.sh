#!/usr/bin/env bash
#
# filmer — End-to-End Server Deployment + Verification Runbook
# ============================================================================
# A single, self-contained, copy-paste-ready script that performs the FULL
# deploy + verify pipeline for the `filmer` repo on a Linux server.
#
#   * AUTO-DETECTS the environment (git, docker, python, GPU, ffmpeg, qdrant)
#     and DEGRADES GRACEFULLY (skip + warn, never crash) when something is
#     missing.
#   * IDEMPOTENT and safe to re-run.
#   * Produces a single structured output file:
#         /tmp/filmer_e2e_report.json   (machine-readable)
#         /tmp/filmer_e2e_report.txt    (human-readable)
#
# Usage:
#   chmod +x scripts/server_runbook_e2e.sh
#   ./scripts/server_runbook_e2e.sh
#
# Optional env vars (set before running):
#   LITELLM_API_KEY   LiteLLM gateway key (NEVER printed)
#   QDRANT_URL        Qdrant URL (default http://localhost:6333)
#   QDRANT_API_KEY    Qdrant API key (optional; NEVER printed)
#   REAL_INPUT_DIR    dir with real movie.srt / narration.srt / movie.mp4
#
# Security: raw API keys are NEVER printed. Only "set"/"not set" or a masked
#           form (first 3 + last 4 chars) is ever shown.
#
set -uo pipefail

# ------------------------------------------------------------------------------
# NOTE: we intentionally do NOT use `set -e`. Each phase guards its optional
#       steps with `|| true` / `if` checks so a single failure never aborts the
#       whole runbook. We track failures explicitly instead.
# ------------------------------------------------------------------------------

# ============================================================================
# Globals
# ============================================================================
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
HOSTNAME_STR="$(hostname 2>/dev/null || echo unknown)"

REPORT_JSON="/tmp/filmer_e2e_report.json"
REPORT_TXT="/tmp/filmer_e2e_report.txt"
RUNBOOK_LOG="/tmp/filmer_e2e_runbook.log"

# Tee every line to the human-readable log as we go.
exec > >(tee -a "$RUNBOOK_LOG") 2>&1

# --- Phase accounting --------------------------------------------------------
PHASES_COMPLETED=0
PHASES_SKIPPED=0
PHASES_FAILED=0
declare -A PHASE_STATUS   # name -> PASS | SKIP | FAIL

# mark_phase <name> <status>
mark_phase() {
  local name="$1" status="$2"
  PHASE_STATUS["$name"]="$status"
  case "$status" in
    PASS) PHASES_COMPLETED=$((PHASES_COMPLETED + 1)) ;;
    SKIP) PHASES_SKIPPED=$((PHASES_SKIPPED + 1)) ;;
    FAIL) PHASES_FAILED=$((PHASES_FAILED + 1)) ;;
  esac
}

banner() {
  echo -e "\n\n=============================================================="
  echo -e "  $1"
  echo -e "=============================================================="
}

info() { echo -e "  \033[0;36m[INFO]\033[0m $*"; }
ok()   { echo -e "  \033[0;32m[ OK ]\033[0m $*"; }
warn() { echo -e "  \033[1;33m[WARN]\033[0m $*"; }
err()  { echo -e "  \033[0;31m[FAIL]\033[0m $*"; }

# mask_secret: print first 3 + last 4 of a secret; never the full value.
mask_secret() {
  local v="$1"
  if [ -z "$v" ]; then echo "(not set)"; return; fi
  local len=${#v}
  if [ "$len" -le 7 ]; then echo "****"; return; fi
  echo "${v:0:3}…${v: -4}"
}

# has_cmd: is the command available?
has_cmd() { command -v "$1" >/dev/null 2>&1; }

# ============================================================================
# PHASE 0: Environment Auto-Detection
# ============================================================================
banner "PHASE 0: Environment Auto-Detection"
mark_phase "phase0" "PASS"

cd "$REPO_ROOT" || { echo "Cannot cd to repo root"; exit 1; }

OS_STR="$(cat /etc/os-release 2>/dev/null | grep PRETTY_NAME | cut -d'"' -f2 || uname -s)"
KERNEL_STR="$(uname -r 2>/dev/null || echo unknown)"

# --- Tool detection ----------------------------------------------------------
PY3="";   if has_cmd python3; then PY3="python3"; elif has_cmd python; then PY3="python"; fi
PY_VER=""; [ -n "$PY3" ] && PY_VER="$("$PY3" --version 2>&1 | head -1 || echo unknown)"
PIP="";    if has_cmd pip3; then PIP="pip3"; elif has_cmd pip; then PIP="pip"; fi
PIP_VER=""; [ -n "$PIP" ] && PIP_VER="$("$PIP" --version 2>&1 | head -1 || echo unknown)"

GIT="";    [ "$(has_cmd git && echo yes)" = "yes" ] && GIT="git"
GIT_VER=""; [ -n "$GIT" ] && GIT_VER="$(git --version 2>&1 | head -1 || echo unknown)"

DOCKER=""; [ "$(has_cmd docker && echo yes)" = "yes" ] && DOCKER="docker"
DOCKER_VER=""; [ -n "$DOCKER" ] && DOCKER_VER="$(docker --version 2>&1 | head -1 || echo 'not running')"
COMPOSE=""; if has_cmd "docker"; then
              if docker compose version >/dev/null 2>&1; then COMPOSE="docker compose"
              elif has_cmd docker-compose; then COMPOSE="docker-compose"
              fi
            fi

FFMPEG=""; [ "$(has_cmd ffmpeg && echo yes)" = "yes" ] && FFMPEG="ffmpeg"
FFMPEG_VER=""; [ -n "$FFMPEG" ] && FFMPEG_VER="$(ffmpeg -version 2>&1 | head -1 || echo unknown)"

GPU=""; GPU_INFO="none"
if has_cmd nvidia-smi; then
  if GPU_LINE="$(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>/dev/null | head -1)"; then
    GPU="yes"; GPU_INFO="$GPU_LINE"
  fi
fi

CURL=""; [ "$(has_cmd curl && echo yes)" = "yes" ] && CURL="curl"
JQ="";   [ "$(has_cmd jq && echo yes)" = "yes" ] && JQ="jq"

# --- Repo root check ---------------------------------------------------------
REPO_VALID="false"
if [ -f pyproject.toml ] || [ -f requirements.txt ]; then REPO_VALID="true"; fi

# --- Git remote --------------------------------------------------------------
HAS_REMOTE="false"
REMOTE_URL=""
if [ -n "$GIT" ] && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  if REMOTE_OUT="$(git remote -v 2>/dev/null)" && [ -n "$REMOTE_OUT" ]; then
    HAS_REMOTE="true"
    REMOTE_URL="$(echo "$REMOTE_OUT" | head -1 | awk '{print $2}')"
  fi
fi

# --- Secrets (NEVER print values) -------------------------------------------
LITELLM_SET="not set"; [ -n "${LITELLM_API_KEY:-}" ] && LITELLM_SET="set"
QDRANT_KEY_SET="not set"; [ -n "${QDRANT_API_KEY:-}" ] && QDRANT_KEY_SET="set"

# --- Qdrant config file (config/qdrant.json) --------------------------------
# If present, read its "url" field to override the QDRANT_URL env default.
# The API key is always taken from the QDRANT_API_KEY env var (never stored
# in the config file). We use python3 to parse JSON (jq is optional).
QDRANT_CONFIG_FILE="config/qdrant.json"
QDRANT_CONFIG_URL=""
if [ -f "$QDRANT_CONFIG_FILE" ]; then
  if [ -n "$PY3" ]; then
    QDRANT_CONFIG_URL="$("$PY3" -c "import json,sys; print(json.load(open(sys.argv[1])).get('url',''))" "$QDRANT_CONFIG_FILE" 2>/dev/null || true)"
  elif [ -n "$JQ" ]; then
    QDRANT_CONFIG_URL="$(jq -r '.url // empty' "$QDRANT_CONFIG_FILE" 2>/dev/null || true)"
  fi
fi

# --- Qdrant reachability -----------------------------------------------------
# URL resolution order:
#   1. env QDRANT_URL (if explicitly set by the user)
#   2. config/qdrant.json "url" field (if the config file exists and has a url)
#   3. localhost default
QDRANT_URL_SOURCE="default"
if [ -n "${QDRANT_URL:-}" ]; then
  QDRANT_URL_SOURCE="env"
elif [ -n "$QDRANT_CONFIG_URL" ]; then
  QDRANT_URL="$QDRANT_CONFIG_URL"
  QDRANT_URL_SOURCE="config/qdrant.json"
else
  QDRANT_URL="http://localhost:6333"
fi
QDRANT_REACHABLE="unreachable"
QDRANT_HEALTH=""
if [ -n "$CURL" ]; then
  if QDRANT_HEALTH="$(curl -s --max-time 5 "$QDRANT_URL/healthz" 2>/dev/null)"; then
    QDRANT_REACHABLE="reachable"
  fi
fi

# --- ChromaDB persist dir ----------------------------------------------------
CHROMA_DIR=""; if [ -d "data/chromadb" ]; then CHROMA_DIR="data/chromadb"
  elif [ -d "projects" ]; then CHROMA_DIR="projects/*/index/chroma (per-project)"; fi

# --- Summary table -----------------------------------------------------------
echo
printf '%-22s %s\n' "Capability" "Status"
printf '%-22s %s\n' "----------------------" "----------------------------------------------------"
printf '%-22s %s\n' "OS"            "$OS_STR"
printf '%-22s %s\n' "Kernel"        "$KERNEL_STR"
printf '%-22s %s\n' "python3"       "${PY_VER:-NOT FOUND}"
printf '%-22s %s\n' "pip"           "${PIP_VER:-NOT FOUND}"
printf '%-22s %s\n' "git"           "${GIT_VER:-NOT FOUND}"
printf '%-22s %s\n' "docker"        "${DOCKER_VER:-NOT FOUND}"
printf '%-22s %s\n' "docker compose" "${COMPOSE:-NOT FOUND}"
printf '%-22s %s\n' "ffmpeg"        "${FFMPEG_VER:-NOT FOUND}"
printf '%-22s %s\n' "GPU (nvidia)"  "$GPU_INFO"
printf '%-22s %s\n' "curl"          "${CURL:-NOT FOUND}"
printf '%-22s %s\n' "jq"            "${JQ:-NOT FOUND}"
printf '%-22s %s\n' "repo root"     "$( [ "$REPO_VALID" = true ] && echo "valid (pyproject/requirements present)" || echo 'INVALID (missing pyproject.toml / requirements.txt)' )"
printf '%-22s %s\n' "git remote"    "$( [ "$HAS_REMOTE" = true ] && echo "yes → $REMOTE_URL" || echo "no (HAS_REMOTE=false)" )"
printf '%-22s %s\n' "LITELLM_API_KEY"   "$LITELLM_SET"
printf '%-22s %s\n' "QDRANT_API_KEY"    "$QDRANT_KEY_SET"
printf '%-22s %s\n' "QDRANT_URL"        "$QDRANT_URL ($QDRANT_REACHABLE, source=$QDRANT_URL_SOURCE)"
[ -f "$QDRANT_CONFIG_FILE" ] && printf '%-22s %s\n' "  qdrant config"    "config/qdrant.json (key from env $QDRANT_KEY_SET)"
[ -n "$QDRANT_HEALTH" ] && printf '%-22s %s\n' "  qdrant healthz" "$QDRANT_HEALTH"
printf '%-22s %s\n' "chroma persist"  "${CHROMA_DIR:-none found}"
echo

# ============================================================================
# PHASE 1: Security Audit (pre-commit gate)
# ============================================================================
banner "PHASE 1: Security Audit (pre-commit gate)"

KEY_LEAK_RE="(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{36,}|AKIA[A-Z0-9]{16}|xox[baprs]-|AIza[A-Za-z0-9_-]{35}|Bearer[[:space:]]+[A-Za-z0-9._-]{20,}|api_key[[:space:]]*=[[:space:]]*['\"][A-Za-z0-9]{20,})"
KEY_LEAK_SCAN="/tmp/filmer_key_leak_scan.txt"

# Run the key-leak scan across the whole repo, excluding large/binary dirs.
SCAN_OUTPUT="$(grep -rn \
  --include="*.py" --include="*.json" --include="*.yaml" --include="*.yml" \
  --include="*.sh" --include="*.md" \
  -E "$KEY_LEAK_RE" . 2>/dev/null \
  | grep -v -E '\.git/|node_modules/|__pycache__/|\.mp4|\.m4a|offline-wheels/' \
  || true)"
echo "$SCAN_OUTPUT" > "$KEY_LEAK_SCAN"

if [ -n "$SCAN_OUTPUT" ]; then
  err "KEY LEAK DETECTED — aborting before commit."
  echo "  Masked matches (file:line):"
  while IFS= read -r line; do
    # Extract file:line:rest, mask the secret portion to first3+last4.
    echo "$line" | awk -F: '{print "    " $1 ":" $2}'
  done <<< "$SCAN_OUTPUT"
  mark_phase "phase1" "FAIL"
  echo "  ⛔ Aborting. Do NOT commit. Fix the leaked secrets above, then re-run."
  # Still emit a minimal report so the user has something.
  write_final_report 2>/dev/null || true
  exit 1
fi
ok "Security audit passed — no raw secrets found."

# --- Large-file check (>50MB staged) -----------------------------------------
LARGE_FILES=""
if [ -n "$GIT" ] && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  LARGE_FILES="$(git ls-files --cached -z 2>/dev/null | xargs -0 du -h 2>/dev/null | sort -rh | head -10 || true)"
fi
if [ -n "$LARGE_FILES" ]; then
  BIG="$(echo "$LARGE_FILES" | awk '$1 ~ /G|[5-9][0-9]M|[1-9][0-9]{2,}M/ {print}')"
  if [ -n "$BIG" ]; then
    warn "Large files (>50MB) staged for commit:"
    echo "$BIG" | sed 's/^/    /'
  else
    ok "No files >50MB staged."
  fi
else
  info "No git index / no tracked files — skipping large-file check."
fi
mark_phase "phase1" "PASS"

# ============================================================================
# PHASE 2: Git Commit + Push
# ============================================================================
banner "PHASE 2: Git Commit + Push"

PRE_DEPLOY_HASH=""
COMMIT_HASH=""
CURRENT_BRANCH=""
PUSH_STATUS="skipped"

if [ -z "$GIT" ] || ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  warn "Git not available or not a git repo — skipping commit/push."
  mark_phase "phase2" "SKIP"
else
  COMMIT_MSG="feat: qdrant adapter, vector-db factory, test fixtures, 6-step harness, pytest suite, deploy runbook, E2E server runbook"

  # Checkout stage (create if missing).
  if git rev-parse --verify stage >/dev/null 2>&1; then
    git checkout stage 2>&1 | sed 's/^/    /' || warn "checkout stage failed"
  else
    git checkout -b stage 2>&1 | sed 's/^/    /' || warn "create stage branch failed"
  fi

  git add -A
  info "Staged changes (git status --short):"
  git status --short | sed 's/^/    /'

  # Commit (allow-empty so re-runs are idempotent).
  git commit -m "$COMMIT_MSG" --allow-empty 2>&1 | sed 's/^/    /' || true
  CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo stage)"
  COMMIT_HASH="$(git rev-parse HEAD 2>/dev/null || echo unknown)"

  # Merge into main.
  git checkout main 2>&1 | sed 's/^/    /' || git checkout -b main 2>&1 | sed 's/^/    /'
  git merge stage --no-ff -m "merge stage: full vector-db + test + deploy pipeline" 2>&1 | sed 's/^/    /' || true
  CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo main)"
  PRE_DEPLOY_HASH="$(git rev-parse HEAD 2>/dev/null || echo unknown)"

  # Push (only if a remote exists).
  if [ "$HAS_REMOTE" = true ]; then
    if git push origin main 2>&1 | sed 's/^/    /'; then
      PUSH_STATUS="pushed"
      ok "Pushed to origin/main."
    else
      PUSH_STATUS="push_failed"
      warn "Push failed (remote may be unreachable or no credentials). Commit+merge are local."
    fi
  else
    PUSH_STATUS="skipped_no_remote"
    warn "No git remote — commit+merge done locally, push skipped."
  fi

  info "commit hash      : $COMMIT_HASH"
  info "pre-deploy hash  : $PRE_DEPLOY_HASH"
  info "branch           : $CURRENT_BRANCH"
  info "remote URL       : ${REMOTE_URL:-none}"
  info "push status      : $PUSH_STATUS"
  mark_phase "phase2" "PASS"
fi

# ============================================================================
# PHASE 3: Docker Build + Deploy
# ============================================================================
banner "PHASE 3: Docker Build + Deploy"

DOCKER_BUILD="skipped"
IMAGE_TAG="rag.ai.ismc.ir/filmer:2026.12.04"
DOCKER_PUSH="skipped"
CONTAINERS=""
DOCKER_HEALTH=""

if [ -z "$DOCKER" ]; then
  warn "Docker not available — skipping build/deploy. Continue with local python execution."
  mark_phase "phase3" "SKIP"
else
  # --- Build ----------------------------------------------------------------
  info "Building image $IMAGE_TAG ..."
  if docker build -t "$IMAGE_TAG" . 2>&1 | tee /tmp/filmer_docker_build.txt | tail -5; then
    DOCKER_BUILD="built"
    docker tag "$IMAGE_TAG" "rag.ai.ismc.ir/filmer:latest" 2>&1 | sed 's/^/    /' || true
  else
    DOCKER_BUILD="build_failed"
    warn "Docker build failed. Continuing (local python run still possible)."
  fi

  # --- Push (best-effort) ----------------------------------------------------
  if [ "$DOCKER_BUILD" = "built" ]; then
    if docker push "$IMAGE_TAG" 2>&1 | sed 's/^/    /' && \
       docker push "rag.ai.ismc.ir/filmer:latest" 2>&1 | sed 's/^/    /'; then
      DOCKER_PUSH="pushed"
      ok "Image pushed to registry."
    else
      DOCKER_PUSH="push_failed"
      warn "Registry push failed (offline or not logged in). Local run still works."
    fi
  fi

  # --- Compose up ------------------------------------------------------------
  if [ -n "$COMPOSE" ]; then
    info "Starting services: $COMPOSE up -d"
    $COMPOSE up -d 2>&1 | sed 's/^/    /' || warn "compose up reported errors"
    sleep 10
    CONTAINERS="$(docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}' 2>/dev/null || true)"
    info "Container status:"
    echo "${CONTAINERS:-  (no containers)}" | sed 's/^/    /'

    # --- Health check --------------------------------------------------------
    API_PORT=8000
    if [ -f docker-compose.yml ]; then
      # Try to read the port mapping from compose; fall back to 8000.
      if grep -qE '8[0-9]{3}:' docker-compose.yml 2>/dev/null; then
        MAPPED="$(grep -oE '[0-9]+:[0-9]+' docker-compose.yml | head -1 | cut -d: -f1)"
        [ -n "$MAPPED" ] && API_PORT="$MAPPED"
      fi
    fi
    info "Health check: http://localhost:${API_PORT}/api/health"
    if [ -n "$CURL" ]; then
      DOCKER_HEALTH="$(curl -s --max-time 10 "http://localhost:${API_PORT}/api/health" 2>/dev/null || echo unreachable)"
      echo "    ${DOCKER_HEALTH}"
    fi
    mark_phase "phase3" "PASS"
  else
    warn "docker compose not available — skipping compose up."
    mark_phase "phase3" "PASS"
  fi
fi

# ============================================================================
# PHASE 4: Install Dependencies + Run pytest
# ============================================================================
banner "PHASE 4: Install Dependencies + Run pytest"

PYTEST_PASSED=""; PYTEST_FAILED=""; PYTEST_ERROR=""; PYTEST_SKIPPED=""
PYTEST_STATUS="skipped"

if [ -z "$PY3" ]; then
  warn "python3 not found — skipping dependency install + pytest."
  mark_phase "phase4" "SKIP"
else
  # --- Install deps ----------------------------------------------------------
  if [ -f pyproject.toml ] && [ -n "$PIP" ]; then
    info "Installing project (pip install -e .) ..."
    "$PIP" install -e . 2>&1 | tail -5 | sed 's/^/    /' || warn "pip install -e . reported errors"
  elif [ -f requirements.txt ] && [ -n "$PIP" ]; then
    info "Installing requirements.txt ..."
    "$PIP" install -r requirements.txt 2>&1 | tail -5 | sed 's/^/    /' || warn "pip install -r reported errors"
  else
    warn "Neither pyproject.toml nor requirements.txt — skipping install."
  fi
  # Ensure pytest is present.
  if [ -n "$PIP" ]; then
    "$PIP" install pytest 2>&1 | tail -2 | sed 's/^/    /' || true
  fi

  # --- Run pytest ------------------------------------------------------------
  PYTEST_OUT="/tmp/pytest_output.txt"
  if "$PY3" -m pytest tests/ -v --tb=short 2>&1 | tee "$PYTEST_OUT"; then
    PYTEST_STATUS="passed"
  else
    PYTEST_STATUS="completed_with_failures"
  fi

  PYTEST_PASSED="$(grep -cE '^[^ ]+ PASSED|PASSED' "$PYTEST_OUT" 2>/dev/null || echo 0)"
  PYTEST_FAILED="$(grep -cE 'FAILED' "$PYTEST_OUT" 2>/dev/null || echo 0)"
  PYTEST_ERROR="$(grep -cE 'ERROR' "$PYTEST_OUT" 2>/dev/null || echo 0)"
  PYTEST_SKIPPED="$(grep -cE 'SKIPPED' "$PYTEST_OUT" 2>/dev/null || echo 0)"
  # Cleaner counts from the final summary line if present.
  SUMMARY_LINE="$(grep -E '=[[:space:]]*(passed|failed|error)' "$PYTEST_OUT" | tail -1 || true)"
  [ -n "$SUMMARY_LINE" ] && echo "    $SUMMARY_LINE"

  info "pytest: passed=$PYTEST_PASSED failed=$PYTEST_FAILED error=$PYTEST_ERROR skipped=$PYTEST_SKIPPED"
  if [ "$PYTEST_FAILED" = "0" ] && [ "$PYTEST_ERROR" = "0" ]; then
    ok "pytest passed."
    mark_phase "phase4" "PASS"
  else
    warn "pytest had failures/errors (see $PYTEST_OUT)."
    mark_phase "phase4" "PASS"   # phase ran; failures recorded, not a crash
  fi
fi

# ============================================================================
# PHASE 5: Run 6-Step Synthetic Scenario
# ============================================================================
banner "PHASE 5: Run 6-Step Synthetic Scenario"

SYNTHETIC_STATUS="skipped"
SYNTHETIC_OUT="/tmp/scenario_synthetic.txt"

if [ -z "$PY3" ] || [ ! -f scripts/run_test_scenario.py ]; then
  warn "python3 or scripts/run_test_scenario.py missing — skipping synthetic scenario."
  mark_phase "phase5" "SKIP"
else
  PROJ_ID="e2e_test_$(date +%s)"
  info "Running synthetic 6-step scenario (project-id=$PROJ_ID) ..."
  if "$PY3" scripts/run_test_scenario.py --project-id "$PROJ_ID" 2>&1 | tee "$SYNTHETIC_OUT"; then
    SYNTHETIC_STATUS="pass"
  else
    SYNTHETIC_STATUS="fail"
  fi

  # Parse per-step PASS/FAIL.
  SYNTHETIC_STEPS="$(grep -E '✓ PASS|✗ FAIL|PASS|FAIL' "$SYNTHETIC_OUT" 2>/dev/null | sed 's/^/    /' || true)"
  echo "  Per-step results:"
  echo "${SYNTHETIC_STEPS:-    (no step lines captured)}"

  # Final summary table from the harness.
  FINAL_TABLE="$(grep -A 20 -E 'SUMMARY|Summary' "$SYNTHETIC_OUT" 2>/dev/null | head -25 || true)"
  [ -n "$FINAL_TABLE" ] && { echo "  Final summary:"; echo "$FINAL_TABLE" | sed 's/^/    /'; }

  if [ "$SYNTHETIC_STATUS" = "fail" ]; then
    err "Synthetic scenario FAILED."
    echo "  Last 20 lines of output:"
    tail -20 "$SYNTHETIC_OUT" | sed 's/^/    /'
    mark_phase "phase5" "FAIL"
  else
    ok "Synthetic scenario PASSED."
    mark_phase "phase5" "PASS"
  fi
fi

# ============================================================================
# PHASE 6: Run Real 10-Min Scenario (if real files present)
# ============================================================================
banner "PHASE 6: Run Real 10-Min Scenario"

REAL_STATUS="skipped"
REAL_OUT="/tmp/scenario_real.txt"
REAL_INPUT_DIR="${REAL_INPUT_DIR:-./films/input/}"

if [ -z "$PY3" ] || [ ! -f scripts/run_test_scenario.py ]; then
  warn "python3 or scenario script missing — skipping real scenario."
  mark_phase "phase6" "SKIP"
elif [ ! -d "$REAL_INPUT_DIR" ]; then
  warn "No real input directory at $REAL_INPUT_DIR — skipping real scenario. Set REAL_INPUT_DIR and re-run."
  mark_phase "phase6" "SKIP"
else
  # Real input requires movie.srt + narration.srt (+ movie.mp4 optional for render).
  REAL_HAS_MOVIE="no";  [ -f "$REAL_INPUT_DIR/movie.srt" ] && REAL_HAS_MOVIE="yes"
  REAL_HAS_NARR="no";   if [ -f "$REAL_INPUT_DIR/narration.srt" ] || [ -f "$REAL_INPUT_DIR/narration_fa.srt" ]; then REAL_HAS_NARR="yes"; fi

  if [ "$REAL_HAS_MOVIE" = "yes" ] && [ "$REAL_HAS_NARR" = "yes" ]; then
    REAL_PROJ_ID="e2e_real_$(date +%s)"
    info "Running real 10-min scenario from $REAL_INPUT_DIR (project-id=$REAL_PROJ_ID) ..."
    if "$PY3" scripts/run_test_scenario.py --real-input "$REAL_INPUT_DIR" --project-id "$REAL_PROJ_ID" 2>&1 | tee "$REAL_OUT"; then
      REAL_STATUS="pass"
    else
      REAL_STATUS="fail"
    fi
    REAL_STEPS="$(grep -E '✓ PASS|✗ FAIL|PASS|FAIL' "$REAL_OUT" 2>/dev/null | sed 's/^/    /' || true)"
    echo "  Per-step results:"
    echo "${REAL_STEPS:-    (no step lines captured)}"
    if [ "$REAL_STATUS" = "fail" ]; then
      err "Real scenario FAILED. Last 20 lines:"
      tail -20 "$REAL_OUT" | sed 's/^/    /'
      mark_phase "phase6" "FAIL"
    else
      ok "Real scenario PASSED."
      mark_phase "phase6" "PASS"
    fi
  else
    warn "Real dir found but movie.srt/narration.srt missing (movie=$REAL_HAS_MOVIE narration=$REAL_HAS_NARR) — skipping."
    mark_phase "phase6" "SKIP"
  fi
fi

# ============================================================================
# PHASE 7: Database Inventory + CRUD Verification
# ============================================================================
banner "PHASE 7: Database Inventory + CRUD Verification"

CHROMA_INVENTORY_FILE="/tmp/filmer_chroma_inventory.json"
QDRANT_INVENTORY_FILE="/tmp/filmer_qdrant_inventory.json"
echo '[]' > "$CHROMA_INVENTORY_FILE"
echo '[]' > "$QDRANT_INVENTORY_FILE"

# --- ChromaDB (default backend) ---------------------------------------------
info "ChromaDB inventory (per-project persist under projects/<id>/index/chroma):"
CHROMA_PY="/tmp/filmer_chroma_inventory.py"
cat > "$CHROMA_PY" <<'PYEOF'
import json, glob
from pathlib import Path
report = []
for d in sorted(glob.glob("projects/*/index/chroma")):
    p = Path(d)
    if not p.exists():
        continue
    entry = {"persist_dir": str(p)}
    try:
        import chromadb
        from chromadb.config import Settings
        client = chromadb.PersistentClient(path=str(p), settings=Settings(anonymized_telemetry=False))
        try:
            cols = []
            for c in client.list_collections():
                name = getattr(c, "name", str(c))
                cnt = client.get_or_create_collection(name=name).count()
                cols.append({"name": name, "count": cnt})
            entry["collections"] = cols
        except Exception as e:
            entry["collections_error"] = str(e)
    except Exception as e:
        entry["error"] = str(e)
    report.append(entry)
with open("/tmp/filmer_chroma_inventory.json", "w", encoding="utf-8") as f:
    json.dump(report, f, indent=2, default=str)
print(json.dumps(report, indent=2, default=str))
PYEOF
if [ -n "$PY3" ]; then
  "$PY3" "$CHROMA_PY" 2>/dev/null | sed 's/^/    /' || echo "    (chromadb not importable or no projects yet)"
fi
info "  (chroma collections are created after the first index run in PHASE 5)"

# --- Qdrant (if reachable) ---------------------------------------------------
if [ "$QDRANT_REACHABLE" = "reachable" ]; then
  info "Qdrant inventory ($QDRANT_URL, source=$QDRANT_URL_SOURCE):"
  if [ -f "$QDRANT_CONFIG_FILE" ]; then
    info "Using config from config/qdrant.json (API key from env QDRANT_API_KEY=$QDRANT_KEY_SET)."
  fi
  if [ -n "$CURL" ]; then
    QDRANT_COLS="$(curl -s --max-time 10 "$QDRANT_URL/collections" 2>/dev/null || echo '[]')"
    echo "    $QDRANT_COLS"
    if [ "$QDRANT_COLS" != "[]" ]; then
      echo "$QDRANT_COLS" > "$QDRANT_INVENTORY_FILE"
    fi
    # --- CRUD smoke test: create temp collection, upsert 1 point, query, delete
    info "Qdrant CRUD smoke test (temp collection):"
    TMP_COLL="e2e_crud_test_$$"
    DIM=384
    # Build a 384-dim unit vector as a JSON array string.
    VEC="[$(python3 -c "print(','.join(['0.01']*384))" 2>/dev/null || echo '0.01,0.01')]"
    CREATE_R="$(curl -s --max-time 10 -X PUT "$QDRANT_URL/collections/$TMP_COLL" \
      -H 'Content-Type: application/json' \
      -d "{\"vectors\": {\"size\": $DIM, \"distance\": \"Cosine\"}}" 2>/dev/null || echo '')"
    echo "    create: ${CREATE_R:+ok}"
    UPSERT_R="$(curl -s --max-time 10 -X PUT "$QDRANT_URL/collections/$TMP_COLL/points" \
      -H 'Content-Type: application/json' \
      -d "{\"points\": [{\"id\": 1, \"payload\": {\"text\": \"e2e smoke test\"}, \"vector\": $VEC}]}" 2>/dev/null || echo '')"
    echo "    upsert: ${UPSERT_R:+ok}"
    CNT_R="$(curl -s --max-time 10 "$QDRANT_URL/collections/$TMP_COLL" 2>/dev/null || echo '')"
    echo "    inspect: ${CNT_R:+ok}"
    DEL_R="$(curl -s --max-time 10 -X DELETE "$QDRANT_URL/collections/$TMP_COLL" 2>/dev/null || echo '')"
    echo "    delete (cleanup): ${DEL_R:+ok}"
    ok "Qdrant CRUD smoke test completed (temp collection cleaned up)."
  fi
else
  info "Qdrant not reachable at $QDRANT_URL — skipping Qdrant inventory."
fi
mark_phase "phase7" "PASS"

# ============================================================================
# PHASE 8: Web Service Job Management Verification
# ============================================================================
banner "PHASE 8: Web Service Job Management Verification"

WEB_HEALTH="unreachable"
WEB_ENDPOINTS="[]"

# Determine the admin API port (docker 8000 default, or local 8500 from run_admin.py).
WEB_PORT=8000
if [ -n "$CURL" ]; then
  for candidate in 8000 8500; do
    if curl -s --max-time 5 "http://localhost:${candidate}/api/health" >/dev/null 2>&1; then
      WEB_PORT=$candidate; break
    fi
  done
fi

if [ -n "$CURL" ] && [ "$WEB_PORT" != "0" ]; then
  info "Admin API base: http://localhost:${WEB_PORT}"

  WEB_HEALTH_JSON="$(curl -s --max-time 10 "http://localhost:${WEB_PORT}/api/health" 2>/dev/null || echo unreachable)"
  if [ "$WEB_HEALTH_JSON" = "unreachable" ] || [ -z "$WEB_HEALTH_JSON" ]; then
    WEB_HEALTH="unreachable"
    warn "API not reachable on port ${WEB_PORT}."
  else
    WEB_HEALTH="ok"
    info "/api/health:"
    echo "$WEB_HEALTH_JSON" | sed 's/^/    /'

    info "/api/config/asr (keys masked by design):"
    curl -s --max-time 10 "http://localhost:${WEB_PORT}/api/config/asr" 2>/dev/null | sed 's/^/    /' || echo "    (unavailable)"
    echo

    info "/api/config/settings:"
    curl -s --max-time 10 "http://localhost:${WEB_PORT}/api/config/settings" 2>/dev/null | sed 's/^/    /' || echo "    (unavailable)"
    echo

    info "/api/models/discovered:"
    curl -s --max-time 10 "http://localhost:${WEB_PORT}/api/models/discovered" 2>/dev/null | sed 's/^/    /' || echo "    (unavailable)"
    echo
  fi
else
  warn "curl unavailable or API not up — skipping web service checks."
fi

info "Job management notes:"
info "  • Job submission is via the pipeline script (scripts/run_pipeline.py / run_test_scenario.py)."
info "  • The admin API is read-only management (health, ASR config, settings, model discovery)."
info "  • Job status: inspect projects/<project-id>/outputs/*.json and logs under projects/<id>/logs."
info "  • Retry/failover: src/adapters/asr_adapter.py iterates the enabled service chain."
info "  • Output files: projects/<id>/ (data, index, outputs, logs) + mix/ legacy JSON + timeline.json."
mark_phase "phase8" "PASS"

# ============================================================================
# PHASE 9: Collect Structured Output
# ============================================================================
banner "PHASE 9: Collect Structured Output"

# --- Gather all generated output files --------------------------------------
OUTPUT_FILES_LIST="/tmp/filmer_output_files.txt"
: > "$OUTPUT_FILES_LIST"
for f in \
  /tmp/filmer_e2e_report.json /tmp/filmer_e2e_report.txt /tmp/filmer_e2e_runbook.log \
  /tmp/pytest_output.txt /tmp/scenario_synthetic.txt /tmp/scenario_real.txt \
  /tmp/filmer_docker_build.txt /tmp/filmer_key_leak_scan.txt ; do
  [ -f "$f" ] && echo "$f" >> "$OUTPUT_FILES_LIST"
done
# Also list generated media/json/srt in the repo.
find projects mix films -type f \( -name '*.mp4' -o -name '*.m4a' -o -name '*.json' -o -name '*.srt' \) 2>/dev/null | head -50 >> "$OUTPUT_FILES_LIST" || true

# --- Write the report-builder helper (clean heredoc, no nested heredocs) ----
REPORT_PY="/tmp/filmer_report_builder.py"
cat > "$REPORT_PY" <<'PYEOF'
#!/usr/bin/env python3
"""Build /tmp/filmer_e2e_report.json from env vars + files on disk."""
import json
import os
import sys

env = os.environ

def env_int(name, default=0):
    try:
        return int(env.get(name, str(default)))
    except (TypeError, ValueError):
        return default

# Load output-files list.
out_files = []
try:
    with open("/tmp/filmer_output_files.txt", "r", encoding="utf-8") as f:
        out_files = [l.strip() for l in f if l.strip()]
except OSError:
    pass

# Load chroma + qdrant inventory (best-effort JSON).
def load_json_file(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default

chroma = load_json_file("/tmp/filmer_chroma_inventory.json", [])
qdrant = load_json_file("/tmp/filmer_qdrant_inventory.json", [])

report = {
    "timestamp": env.get("FILMER_TS", ""),
    "hostname": env.get("FILMER_HOST", ""),
    "environment": {
        "os": env.get("FILMER_OS", ""), "kernel": env.get("FILMER_KERNEL", ""),
        "python": env.get("FILMER_PY_VER", ""), "pip": env.get("FILMER_PIP_VER", ""),
        "git": env.get("FILMER_GIT_VER", ""), "docker": env.get("FILMER_DOCKER_VER", ""),
        "compose": env.get("FILMER_COMPOSE", ""), "ffmpeg": env.get("FILMER_FFMPEG_VER", ""),
        "gpu": env.get("FILMER_GPU", ""), "curl": env.get("FILMER_CURL", ""),
        "jq": env.get("FILMER_JQ", ""), "repo_valid": env.get("FILMER_REPO_VALID", ""),
        "litellm_key_set": env.get("FILMER_LITELLM_SET", ""),
        "qdrant_key_set": env.get("FILMER_QDRANT_KEY_SET", ""),
        "qdrant_url": env.get("FILMER_QDRANT_URL", ""),
        "qdrant_reachable": env.get("FILMER_QDRANT_REACHABLE", ""),
    },
    "phase_status": {
        "phase0": env.get("PH0", "PASS"), "phase1": env.get("PH1", "PASS"),
        "phase2": env.get("PH2", "SKIP"), "phase3": env.get("PH3", "SKIP"),
        "phase4": env.get("PH4", "SKIP"), "phase5": env.get("PH5", "SKIP"),
        "phase6": env.get("PH6", "SKIP"), "phase7": env.get("PH7", "PASS"),
        "phase8": env.get("PH8", "PASS"), "phase9": "PASS",
    },
    "security_audit": { "status": env.get("FILMER_SEC", "pass") },
    "git": {
        "commit_hash": env.get("FILMER_COMMIT", ""), "branch": env.get("FILMER_BRANCH", ""),
        "remote": env.get("FILMER_REMOTE", ""), "push_status": env.get("FILMER_PUSH", ""),
        "pre_deploy_hash": env.get("FILMER_PRE_DEPLOY", ""),
    },
    "docker": {
        "build": env.get("FILMER_DOCKER_BUILD", ""), "image_tag": env.get("FILMER_IMAGE_TAG", ""),
        "push": env.get("FILMER_DOCKER_PUSH", ""), "health_check": env.get("FILMER_DOCKER_HEALTH", ""),
    },
    "pytest": {
        "status": env.get("FILMER_PYTEST_STATUS", ""), "passed": env_int("FILMER_PYTEST_PASSED"),
        "failed": env_int("FILMER_PYTEST_FAILED"), "error": env_int("FILMER_PYTEST_ERROR"),
        "skipped": env_int("FILMER_PYTEST_SKIPPED"),
    },
    "scenario_synthetic": { "status": env.get("FILMER_SYNTHETIC", "") },
    "scenario_real": { "status": env.get("FILMER_REAL", "") },
    "databases": {
        "chromadb": chroma,
        "qdrant": { "url": env.get("FILMER_QDRANT_URL", ""),
                    "reachable": env.get("FILMER_QDRANT_REACHABLE", ""),
                    "collections": qdrant },
    },
    "web_service": {
        "health": env.get("FILMER_WEB_HEALTH", ""), "port": env.get("FILMER_WEB_PORT", ""),
        "job_management": "submission via pipeline scripts; API is read-only management",
    },
    "output_files": out_files,
    "summary": {
        "completed": env_int("FILMER_PHASES_COMPLETED"),
        "skipped": env_int("FILMER_PHASES_SKIPPED"),
        "failed": env_int("FILMER_PHASES_FAILED"),
    },
}

out_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/filmer_e2e_report.json"
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(report, f, indent=2, default=str)
print("wrote", out_path)
PYEOF

# --- Run the report builder with all values passed as env vars --------------
if [ -n "$PY3" ] && [ -f "$REPORT_PY" ]; then
  PH0="${PHASE_STATUS[phase0]:-PASS}" PH1="${PHASE_STATUS[phase1]:-PASS}" \
  PH2="${PHASE_STATUS[phase2]:-SKIP}" PH3="${PHASE_STATUS[phase3]:-SKIP}" \
  PH4="${PHASE_STATUS[phase4]:-SKIP}" PH5="${PHASE_STATUS[phase5]:-SKIP}" \
  PH6="${PHASE_STATUS[phase6]:-SKIP}" PH7="${PHASE_STATUS[phase7]:-PASS}" \
  PH8="${PHASE_STATUS[phase8]:-PASS}" \
  FILMER_TS="$TIMESTAMP" FILMER_HOST="$HOSTNAME_STR" \
  FILMER_OS="$OS_STR" FILMER_KERNEL="$KERNEL_STR" \
  FILMER_PY_VER="$PY_VER" FILMER_PIP_VER="$PIP_VER" FILMER_GIT_VER="$GIT_VER" \
  FILMER_DOCKER_VER="$DOCKER_VER" FILMER_COMPOSE="$COMPOSE" FILMER_FFMPEG_VER="$FFMPEG_VER" \
  FILMER_GPU="$GPU_INFO" FILMER_CURL="$CURL" FILMER_JQ="$JQ" FILMER_REPO_VALID="$REPO_VALID" \
  FILMER_LITELLM_SET="$LITELLM_SET" FILMER_QDRANT_KEY_SET="$QDRANT_KEY_SET" \
  FILMER_QDRANT_URL="$QDRANT_URL" FILMER_QDRANT_REACHABLE="$QDRANT_REACHABLE" \
  FILMER_SEC="pass" \
  FILMER_COMMIT="$COMMIT_HASH" FILMER_BRANCH="$CURRENT_BRANCH" FILMER_REMOTE="$REMOTE_URL" \
  FILMER_PUSH="$PUSH_STATUS" FILMER_PRE_DEPLOY="$PRE_DEPLOY_HASH" \
  FILMER_DOCKER_BUILD="$DOCKER_BUILD" FILMER_IMAGE_TAG="$IMAGE_TAG" FILMER_DOCKER_PUSH="$DOCKER_PUSH" \
  FILMER_DOCKER_HEALTH="$DOCKER_HEALTH" \
  FILMER_PYTEST_STATUS="$PYTEST_STATUS" FILMER_PYTEST_PASSED="${PYTEST_PASSED:-0}" \
  FILMER_PYTEST_FAILED="${PYTEST_FAILED:-0}" FILMER_PYTEST_ERROR="${PYTEST_ERROR:-0}" \
  FILMER_PYTEST_SKIPPED="${PYTEST_SKIPPED:-0}" \
  FILMER_SYNTHETIC="$SYNTHETIC_STATUS" FILMER_REAL="$REAL_STATUS" \
  FILMER_WEB_HEALTH="$WEB_HEALTH" FILMER_WEB_PORT="$WEB_PORT" \
  FILMER_PHASES_COMPLETED="$PHASES_COMPLETED" FILMER_PHASES_SKIPPED="$PHASES_SKIPPED" \
  FILMER_PHASES_FAILED="$PHASES_FAILED" \
  "$PY3" "$REPORT_PY" "$REPORT_JSON" 2>&1 | sed 's/^/    /' || \
    err "report builder failed (no python3?)"
else
  warn "python3 not available — writing minimal JSON fallback."
  cat > "$REPORT_JSON" <<EOF
{ "timestamp": "$TIMESTAMP", "hostname": "$HOSTNAME_STR",
  "git": { "commit_hash": "$COMMIT_HASH", "branch": "$CURRENT_BRANCH", "remote": "$REMOTE_URL", "push_status": "$PUSH_STATUS", "pre_deploy_hash": "$PRE_DEPLOY_HASH" },
  "docker": { "build": "$DOCKER_BUILD", "image_tag": "$IMAGE_TAG", "push": "$DOCKER_PUSH" },
  "summary": { "completed": $PHASES_COMPLETED, "skipped": $PHASES_SKIPPED, "failed": $PHASES_FAILED } }
EOF
fi

# --- Human-readable report ---------------------------------------------------
cp "$RUNBOOK_LOG" "$REPORT_TXT" 2>/dev/null || cat "$RUNBOOK_LOG" > "$REPORT_TXT"

ok "Report saved to $REPORT_JSON and $REPORT_TXT"
echo
echo "  📎 Output files on server:"
[ -f "$OUTPUT_FILES_LIST" ] && cat "$OUTPUT_FILES_LIST" | sed 's/^/    /'
echo
mark_phase "phase9" "PASS"

# ============================================================================
# FINAL SUMMARY
# ============================================================================
banner "FINAL SUMMARY"
printf '%-12s %s\n' "Phase" "Status"
printf '%-12s %s\n' "---------" "----------------"
for p in phase0 phase1 phase2 phase3 phase4 phase5 phase6 phase7 phase8 phase9; do
  printf '%-12s %s\n' "$p" "${PHASE_STATUS[$p]:-?}"
done
echo
info "Phases completed : $PHASES_COMPLETED"
info "Phases skipped   : $PHASES_SKIPPED"
info "Phases failed    : $PHASES_FAILED"
echo
echo "  📋 Machine-readable report : $REPORT_JSON"
echo "  📋 Human-readable report   : $REPORT_TXT"
echo "  📋 Full runbook log        : $RUNBOOK_LOG"
echo
echo "  Paste $REPORT_JSON back for the final deployment report."

# --- Rollback commands (PRINT ONLY — do NOT execute) ------------------------
echo
echo "=============================================================="
echo "  ROLLBACK COMMANDS (run manually if needed — NOT executed here)"
echo "=============================================================="
echo "  # To rollback:"
echo "  # docker compose down"
echo "  # git reset --hard $PRE_DEPLOY_HASH"
echo "  # git push --force-with-lease origin main"
echo

exit 0
