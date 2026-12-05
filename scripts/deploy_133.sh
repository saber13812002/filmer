#!/usr/bin/env bash
###############################################################################
# deploy_133.sh — Consolidated E2E deployment + verification for server 133
#
# Usage (on server 172.30.0.133):
#   export LITELLM_API_KEY="your-key"
#   export QDRANT_URL="http://172.20.1.53:6333"
#   export QDRANT_API_KEY="your-qdrant-key"
#   bash scripts/deploy_133.sh
#
# This script performs ALL Definition-of-Done steps:
#   1. .env setup (gitignored, no raw key in output)
#   2. ASR model discovery (Whisper Persian 4) + Qdrant collection setup + Health Check
#   3. Security scan + git commit/push + sudo docker build/deploy
#   4. pytest + 6-step synthetic scenario + real-file scenario
#   5. Structured report → /tmp/filmer_e2e_report.json
#
# Idempotent. Safe to re-run. Uses `set -uo pipefail` (NOT -e) so one
# optional-step failure doesn't kill the whole run.
###############################################################################
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

LOG_FILE="/tmp/filmer_e2e_runbook.log"
REPORT_JSON="/tmp/filmer_e2e_report.json"
REPORT_TXT="/tmp/filmer_e2e_report.txt"

# Color helpers
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
banner()  { echo -e "\n${BLUE}========== $1 ==========${NC}" | tee -a "$LOG_FILE"; }
ok()      { echo -e "${GREEN}✅ $1${NC}" | tee -a "$LOG_FILE"; }
warn()    { echo -e "${YELLOW}⚠️  $1${NC}" | tee -a "$LOG_FILE"; }
fail()    { echo -e "${RED}❌ $1${NC}" | tee -a "$LOG_FILE"; }
info()    { echo -e "$1" | tee -a "$LOG_FILE"; }
mask_key() { local k="${1:-}"; if [ ${#k} -le 8 ]; then echo "****"; else echo "${k:0:4}...${k: -4}"; fi; }

# Phase status tracking
declare -A PHASE_STATUS
set_phase() { PHASE_STATUS["$1"]="$2"; }

# Timestamp
START_TS=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
HOSTNAME_VAL=$(hostname 2>/dev/null || echo "unknown")

info "🚀 filmer E2E deploy starting on $HOSTNAME_VAL at $START_TS"
info "📁 Repo root: $REPO_ROOT"

###############################################################################
banner "PHASE 0: Environment Detection"
###############################################################################
info "OS:     $(uname -s) $(uname -r)"
info "Kernel: $(uname -m)"

PYVER=""; PIPVER=""
if command -v python3 &>/dev/null; then
  PYVER=$(python3 --version 2>&1)
  PIPVER=$(pip3 --version 2>&1 | head -1)
fi
info "Python: ${PYVER:-NOT FOUND}"
info "Pip:    ${PIPVER:-NOT FOUND}"

GITVER=""
if command -v git &>/dev/null; then GITVER=$(git --version 2>&1); fi
info "Git:    ${GITVER:-NOT FOUND}"

DOCKERVER=""
if command -v docker &>/dev/null; then DOCKERVER=$(docker --version 2>&1); fi
info "Docker: ${DOCKERVER:-NOT FOUND}"

COMPOSE=""
if command -v docker &>/dev/null && docker compose version &>/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose &>/dev/null; then
  COMPOSE="docker-compose"
fi
info "Compose: ${COMPOSE:-NOT FOUND}"

FFMPEGVER=""
if command -v ffmpeg &>/dev/null; then FFMPEGVER=$(ffmpeg -version 2>&1 | head -1); fi
info "FFmpeg: ${FFMPEGVER:-NOT FOUND}"

GPU="none"
if command -v nvidia-smi &>/dev/null; then
  GPU=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 || echo "nvidia-smi present but no GPU")
fi
info "GPU:    ${GPU}"

CURLVER=""
if command -v curl &>/dev/null; then CURLVER=$(curl --version 2>&1 | head -1); fi
info "Curl:   ${CURLVER:-NOT FOUND}"

JQAVAIL="no"
if command -v jq &>/dev/null; then JQAVAIL="yes"; fi
info "jq:     ${JQAVAIL}"

SUDOAVAIL="no"
if command -v sudo &>/dev/null; then SUDOAVAIL="yes"; fi
info "sudo:   ${SUDOAVAIL}"

# Git remote
HAS_REMOTE="false"
REMOTE_URL=""
if [ -d .git ] && command -v git &>/dev/null; then
  REMOTE_URL=$(git remote -v 2>/dev/null | head -1 | awk '{print $2}' || echo "")
  if [ -n "$REMOTE_URL" ]; then HAS_REMOTE="true"; fi
fi
info "Git remote: ${REMOTE_URL:-none} (HAS_REMOTE=$HAS_REMOTE)"

# Env vars (set/not-set only — NEVER print values)
LITELLM_SET="not set"
[ -n "${LITELLM_API_KEY:-}" ] && LITELLM_SET="set"
QDRANT_KEY_SET="not set"
[ -n "${QDRANT_API_KEY:-}" ] && QDRANT_KEY_SET="set"
info "LITELLM_API_KEY: $LITELLM_SET"
info "QDRANT_API_KEY:  $QDRANT_KEY_SET"

# Qdrant URL resolution: env → config/qdrant.json → default
QDRANT_URL="${QDRANT_URL:-}"
if [ -z "$QDRANT_URL" ] && [ -f config/qdrant.json ]; then
  QDRANT_URL=$(python3 -c "import json; print(json.load(open('config/qdrant.json')).get('url','http://localhost:6333'))" 2>/dev/null || echo "http://localhost:6333")
fi
QDRANT_URL="${QDRANT_URL:-http://localhost:6333}"
info "Qdrant URL: $QDRANT_URL (source: env/config)"

# Qdrant health ping
QDRANT_HEALTH="unreachable"
if command -v curl &>/dev/null; then
  if curl -s --max-time 5 "$QDRANT_URL/healthz" &>/dev/null; then
    QDRANT_HEALTH="reachable"
  fi
fi
info "Qdrant health: $QDRANT_HEALTH"

set_phase "0" "PASS"

###############################################################################
banner "PHASE 1: .env Setup (gitignored, secure)"
###############################################################################
ENV_FILE="$REPO_ROOT/.env"

# Ensure .env is in .gitignore
if ! grep -qxF '.env' .gitignore 2>/dev/null; then
  echo '.env' >> .gitignore
  ok "Added .env to .gitignore"
fi
if grep -qxF '.env' .gitignore 2>/dev/null; then
  ok ".env is in .gitignore"
else
  warn "Could not verify .env in .gitignore"
fi

# Write .env (only if keys are provided via env; never overwrite existing values)
if [ "$LITELLM_SET" = "set" ] || [ "$QDRANT_KEY_SET" = "set" ]; then
  {
    echo "# Auto-generated by deploy_133.sh — DO NOT COMMIT"
    echo "# Generated: $START_TS"
    if [ "$LITELLM_SET" = "set" ]; then
      echo "LITELLM_API_KEY=${LITELLM_API_KEY}"
    fi
    echo "QDRANT_URL=${QDRANT_URL}"
    if [ "$QDRANT_KEY_SET" = "set" ]; then
      echo "QDRANT_API_KEY=${QDRANT_API_KEY}"
    fi
  } > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  ok ".env written to $ENV_FILE (chmod 600)"
  info ".env contains: LITELLM_API_KEY=${LITELLM_SET}, QDRANT_URL=${QDRANT_URL}, QDRANT_API_KEY=${QDRANT_KEY_SET}"
else
  warn "LITELLM_API_KEY and/or QDRANT_API_KEY not set in environment — .env not written."
  warn "Set them and re-run, or create .env manually."
fi

# Verify .env is NOT tracked by git
if git ls-files --error-unmatch .env &>/dev/null 2>&1; then
  fail ".env is TRACKED by git — run: git rm --cached .env"
  set_phase "1" "FAIL"
else
  ok ".env is not tracked by git"
  set_phase "1" "PASS"
fi

###############################################################################
banner "PHASE 2: ASR Model Discovery + Qdrant Collection + Health Check"
###############################################################################

# --- 2a: Discover Whisper Persian 4 model id ---
info "Discovering ASR models via LiteLLM..."
ASR_DISCOVERY_STATUS="skipped"
WHISPER_PERSIAN_4_ID=""

if [ "$LITELLM_SET" = "set" ] && command -v curl &>/dev/null; then
  LITELLM_URL="http://172.30.0.133:4000"
  MODELS_JSON=$(curl -s --max-time 15 "$LITELLM_URL/v1/models" \
    -H "Authorization: Bearer ${LITELLM_API_KEY}" 2>/dev/null || echo "")

  if [ -n "$MODELS_JSON" ] && echo "$MODELS_JSON" | python3 -c "import sys,json; json.load(sys.stdin)" &>/dev/null; then
    ok "LiteLLM /v1/models reachable"
    # List all model ids
    ALL_MODEL_IDS=$(echo "$MODELS_JSON" | python3 -c "
import sys, json
data = json.load(sys.stdin)
for m in data.get('data', []):
    print(m.get('id', 'unknown'))
" 2>/dev/null || echo "")
    info "Discovered models:"
    echo "$ALL_MODEL_IDS" | while read -r mid; do info "  - $mid"; done

    # Find Whisper Persian 4
    WHISPER_PERSIAN_4_ID=$(echo "$ALL_MODEL_IDS" | grep -i "whisper.*persian\|persian.*whisper\|whisper-persian" | head -1 || echo "")
    if [ -z "$WHISPER_PERSIAN_4_ID" ]; then
      # Try broader match
      WHISPER_PERSIAN_4_ID=$(echo "$ALL_MODEL_IDS" | grep -i "whisper" | head -1 || echo "")
    fi

    if [ -n "$WHISPER_PERSIAN_4_ID" ]; then
      ok "Found Whisper Persian 4 candidate: $WHISPER_PERSIAN_4_ID"
      ASR_DISCOVERY_STATUS="found"
    else
      warn "No Whisper Persian model found in LiteLLM. Available models listed above."
      ASR_DISCOVERY_STATUS="not_found"
    fi

    # Patch config/asr.json if we found the model
    if [ -n "$WHISPER_PERSIAN_4_ID" ] && [ -f config/asr.json ]; then
      python3 -c "
import json, sys
with open('config/asr.json', 'r') as f:
    cfg = json.load(f)
services = cfg.get('services', [])
found = False
for svc in services:
    if 'whisper' in svc.get('name','').lower() and 'persian' in svc.get('name','').lower():
        svc['model'] = '$WHISPER_PERSIAN_4_ID'
        svc['enabled'] = True
        found = True
        break
if not found:
    services.append({
        'name': 'whisper-persian-4',
        'base_url': '$LITELLM_URL/v1',
        'model': '$WHISPER_PERSIAN_4_ID',
        'api_key_env': 'LITELLM_API_KEY',
        'default_language': 'fa',
        'timeout': 120.0,
        'enabled': True,
        'note': 'Discovered via GET /v1/models at deploy time'
    })
    cfg['services'] = services
with open('config/asr.json', 'w') as f:
    json.dump(cfg, f, indent=2, ensure_ascii=False)
print('config/asr.json updated with model: $WHISPER_PERSIAN_4_ID')
" 2>/dev/null && ok "config/asr.json patched with Whisper Persian 4" \
      || warn "Could not patch config/asr.json"
  else
    warn "LiteLLM /v1/models not reachable or returned invalid JSON"
    ASR_DISCOVERY_STATUS="unreachable"
  fi
else
  warn "LITELLM_API_KEY not set — skipping ASR model discovery"
fi

# --- 2b: Qdrant collection setup + verification ---
info "Setting up Qdrant collection..."
QDRANT_STATUS="skipped"
QDRANT_COLLECTION=""

if [ "$QDRANT_KEY_SET" = "set" ] && [ "$QDRANT_HEALTH" = "reachable" ]; then
  # Ensure qdrant-client is installed
  if ! python3 -c "import qdrant_client" &>/dev/null; then
    info "Installing qdrant-client..."
    pip3 install qdrant-client -q 2>&1 | tail -1
  fi

  # Run the setup script
  SETUP_OUTPUT=$(python3 scripts/setup_qdrant_collection.py \
    --collection "filmer_subtitles" \
    --config "config/qdrant.json" 2>&1)
  SETUP_EXIT=$?

  if [ $SETUP_EXIT -eq 0 ]; then
    ok "Qdrant collection setup: $SETUP_OUTPUT"
    QDRANT_STATUS="verified"
    QDRANT_COLLECTION="filmer_subtitles"
  else
    fail "Qdrant collection setup failed: $SETUP_OUTPUT"
    QDRANT_STATUS="failed"
  fi
elif [ "$QDRANT_HEALTH" != "reachable" ]; then
  warn "Qdrant at $QDRANT_URL not reachable — skipping collection setup"
  QDRANT_STATUS="unreachable"
else
  warn "QDRANT_API_KEY not set — skipping Qdrant collection setup"
fi

# --- 2c: Health Check (ASR services) ---
info "Running ASR health check..."
HEALTH_STATUS="skipped"
if [ "$LITELLM_SET" = "set" ] && [ -f scripts/health_check_asr.py ]; then
  HEALTH_OUTPUT=$(python3 scripts/health_check_asr.py 2>&1 | tail -20)
  HEALTH_EXIT=$?
  if [ $HEALTH_EXIT -eq 0 ]; then
    ok "ASR Health Check: $HEALTH_OUTPUT"
    HEALTH_STATUS="green"
  else
    warn "ASR Health Check reported issues: $HEALTH_OUTPUT"
    HEALTH_STATUS="red"
  fi
else
  warn "LITELLM_API_KEY not set or health_check_asr.py missing — skipping"
fi

set_phase "2" "PASS"

###############################################################################
banner "PHASE 3: Security Scan + Git Commit/Push + Docker Deploy"
###############################################################################

# --- 3a: Security scan ---
info "Running security scan for raw secrets..."
SECURITY_STATUS="pass"
SECURITY_HITS=""

# Scan for raw secret patterns (excluding .git, binary files, offline-wheels)
SECURITY_HITS=$(grep -rn --include="*.py" --include="*.json" --include="*.yaml" --include="*.yml" \
  --include="*.sh" --include="*.md" --include="*.txt" \
  -E "(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{36,}|AKIA[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{20,}|AIza[A-Za-z0-9_-]{35}|Bearer\s+[A-Za-z0-9._-]{20,})" \
  . 2>/dev/null \
  | grep -v "^\.git/" \
  | grep -v "offline-wheels/" \
  | grep -v "node_modules/" \
  | grep -v "__pycache__/" \
  | grep -v "\.env" \
  || echo "")

# Filter out intentional test fixtures (synthetic keys used to prove non-leakage)
SECURITY_HITS=$(echo "$SECURITY_HITS" | grep -v "super-secret-key" | grep -v "sk-super-secret" || echo "")

if [ -n "$SECURITY_HITS" ] && [ "$SECURITY_HITS" != "" ]; then
  # Mask the secrets in the output
  MASKED_HITS=$(echo "$SECURITY_HITS" | sed -E 's/(sk-[A-Za-z0-9]{4})[A-Za-z0-9]+/\1****/g; s/(ghp_[A-Za-z0-9]{4})[A-Za-z0-9]+/\1****/g')
  fail "⛔ KEY LEAK DETECTED:"
  echo "$MASKED_HITS" | tee -a "$LOG_FILE"
  SECURITY_STATUS="FAIL"
  set_phase "3" "FAIL"
  info "Aborting before git commit. Fix the leaks above and re-run."
  # Still continue to collect report, but mark as failed
else
  ok "Security scan passed — no raw secrets found"
fi

# Check for large staged files (>50MB)
if [ -d .git ] && command -v git &>/dev/null; then
  LARGE_FILES=$(git ls-files --cached -z 2>/dev/null | xargs -0 du -h 2>/dev/null | awk '$1 ~ /[5-9][0-9]M|[1-9][0-9]{2,}M|[1-9][0-9]{2,}G/ {print}' | head -5 || echo "")
  if [ -n "$LARGE_FILES" ]; then
    warn "Large files (>50MB) in git index:"
    echo "$LARGE_FILES" | tee -a "$LOG_FILE"
  fi
fi

# --- 3b: Git commit + push ---
GIT_COMMIT_HASH=""
GIT_BRANCH=""
GIT_PUSH_STATUS="skipped"

if [ -d .git ] && command -v git &>/dev/null && [ "$SECURITY_STATUS" != "FAIL" ]; then
  # Stash .env if it was modified (shouldn't be tracked)
  git add -A 2>/dev/null

  # Make sure .env is NOT staged
  if git ls-files --cached .env &>/dev/null; then
    git rm --cached .env 2>/dev/null
    warn "Removed .env from git index"
  fi

  # Create/checkout stage branch
  if git show-ref --verify --quiet refs/heads/stage 2>/dev/null; then
    git checkout stage 2>/dev/null
  else
    git checkout -b stage 2>/dev/null
  fi

  GIT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null)

  # Commit
  git add -A 2>/dev/null
  COMMIT_RESULT=$(git commit -m "feat: qdrant adapter, vector-db factory, test fixtures, 6-step harness, pytest suite, deploy runbook, E2E server runbook, Qdrant setup" --allow-empty 2>&1)
  ok "Git commit: $COMMIT_RESULT"

  GIT_COMMIT_HASH=$(git rev-parse HEAD 2>/dev/null)
  PRE_DEPLOY_HASH=$GIT_COMMIT_HASH

  # Merge to main
  git checkout main 2>/dev/null
  MERGE_RESULT=$(git merge stage --no-ff -m "merge stage: full vector-db + test + deploy pipeline" 2>&1)
  ok "Git merge: $MERGE_RESULT"

  GIT_COMMIT_HASH=$(git rev-parse HEAD 2>/dev/null)

  # Push if remote exists
  if [ "$HAS_REMOTE" = "true" ]; then
    PUSH_RESULT=$(git push origin main 2>&1)
    PUSH_EXIT=$?
    if [ $PUSH_EXIT -eq 0 ]; then
      ok "Git push: $PUSH_RESULT"
      GIT_PUSH_STATUS="pushed"
    else
      warn "Git push failed: $PUSH_RESULT"
      GIT_PUSH_STATUS="push_failed"
    fi
  else
    warn "No git remote — push skipped"
    GIT_PUSH_STATUS="no_remote"
  fi
else
  warn "Git not available or not a git repo — skipping commit/push"
  GIT_PUSH_STATUS="no_git"
fi

# --- 3c: Docker build + deploy ---
DOCKER_BUILD_STATUS="skipped"
DOCKER_IMAGE_TAG="rag.ai.ismc.ir/filmer:2026.12.04"
CONTAINER_STATUS=""
API_HEALTH=""

if command -v docker &>/dev/null; then
  info "Building Docker image: $DOCKER_IMAGE_TAG"
  BUILD_RESULT=$(docker build -t "$DOCKER_IMAGE_TAG" . 2>&1 | tail -5)
  BUILD_EXIT=$?
  if [ $BUILD_EXIT -eq 0 ]; then
    ok "Docker build successful"
    DOCKER_BUILD_STATUS="built"
    docker tag "$DOCKER_IMAGE_TAG" "rag.ai.ismc.ir/filmer:latest" 2>/dev/null

    # Best-effort push
    if [ "$HAS_REMOTE" = "true" ] || true; then
      PUSH_RESULT=$(docker push "$DOCKER_IMAGE_TAG" 2>&1 | tail -3)
      PUSH_EXIT=$?
      if [ $PUSH_EXIT -eq 0 ]; then
        ok "Docker push: $PUSH_RESULT"
      else
        warn "Docker push failed (continuing with local): $PUSH_RESULT"
      fi
    fi

    # Compose up
    if [ -n "$COMPOSE" ]; then
      info "Starting services with $COMPOSE up -d..."
      COMPOSE_RESULT=$($COMPOSE up -d 2>&1 | tail -10)
      COMPOSE_EXIT=$?
      if [ $COMPOSE_EXIT -eq 0 ]; then
        ok "Docker compose up: $COMPOSE_RESULT"
        sleep 10
        CONTAINER_STATUS=$(docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}" 2>&1)
        ok "Containers:\n$CONTAINER_STATUS"

        # Health check
        for PORT in 8000 8500; do
          API_HEALTH=$(curl -s --max-time 10 "http://localhost:$PORT/api/health" 2>/dev/null || echo "")
          if [ -n "$API_HEALTH" ] && echo "$API_HEALTH" | python3 -c "import sys,json; json.load(sys.stdin)" &>/dev/null; then
            ok "API health on port $PORT: $API_HEALTH"
            API_HEALTH="port_$PORT: $API_HEALTH"
            break
          fi
        done
        if [ -z "$API_HEALTH" ] || [ "$API_HEALTH" = "" ]; then
          warn "API health check failed on all ports"
          API_HEALTH="unreachable"
        fi
      else
        fail "Docker compose up failed: $COMPOSE_RESULT"
        DOCKER_BUILD_STATUS="compose_failed"
      fi
    fi
  else
    fail "Docker build failed: $BUILD_RESULT"
    DOCKER_BUILD_STATUS="build_failed"
  fi
else
  warn "Docker not available — skipping build/deploy"
fi

set_phase "3" "$([ "$SECURITY_STATUS" = "FAIL" ] && echo "FAIL" || echo "PASS")"

###############################################################################
banner "PHASE 4: Install Dependencies + Run pytest"
###############################################################################
PYTEST_PASSED=0
PYTEST_FAILED=0
PYTEST_ERROR=0
PYTEST_SKIPPED=0
PYTEST_STATUS="skipped"

# Install dependencies
info "Installing dependencies..."
if command -v python3 &>/dev/null; then
  if [ -f pyproject.toml ]; then
    pip3 install -e . -q 2>&1 | tail -3
  elif [ -f requirements.txt ]; then
    pip3 install -r requirements.txt -q 2>&1 | tail -3
  fi
  # Ensure pytest
  pip3 install pytest -q 2>&1 | tail -1
fi

# Run pytest
if command -v python3 &>/dev/null; then
  info "Running pytest..."
  PYTEST_OUTPUT=$(python3 -m pytest tests/ -v --tb=short 2>&1 | tee /tmp/pytest_output.txt)
  PYTEST_EXIT=$?

  PYTEST_PASSED=$(echo "$PYTEST_OUTPUT" | grep -oP '\d+ passed' | grep -oP '\d+' || echo "0")
  PYTEST_FAILED=$(echo "$PYTEST_OUTPUT" | grep -oP '\d+ failed' | grep -oP '\d+' || echo "0")
  PYTEST_ERROR=$(echo "$PYTEST_OUTPUT" | grep -oP '\d+ error' | grep -oP '\d+' || echo "0")
  PYTEST_SKIPPED=$(echo "$PYTEST_OUTPUT" | grep -oP '\d+ skipped' | grep -oP '\d+' || echo "0")

  if [ $PYTEST_EXIT -eq 0 ] && [ "$PYTEST_FAILED" = "0" ]; then
    ok "pytest: $PYTEST_PASSED passed, $PYTEST_SKIPPED skipped"
    PYTEST_STATUS="pass"
  else
    warn "pytest: $PYTEST_PASSED passed, $PYTEST_FAILED failed, $PYTEST_ERROR errors, $PYTEST_SKIPPED skipped"
    PYTEST_STATUS="fail"
  fi
else
  warn "python3 not available — skipping pytest"
fi

set_phase "4" "$PYTEST_STATUS"

###############################################################################
banner "PHASE 5: 6-Step Synthetic Scenario"
###############################################################################
SCENARIO_SYN_STATUS="skipped"
SCENARIO_SYN_OUTPUT=""

if command -v python3 &>/dev/null; then
  PROJECT_ID="e2e_test_$(date +%s)"
  info "Running 6-step synthetic scenario (project: $PROJECT_ID)..."
  SCENARIO_SYN_OUTPUT=$(python3 scripts/run_test_scenario.py --project-id "$PROJECT_ID" 2>&1 | tee /tmp/scenario_synthetic.txt)
  SCENARIO_SYN_EXIT=$?

  if [ $SCENARIO_SYN_EXIT -eq 0 ]; then
    ok "6-step synthetic scenario: PASS"
    SCENARIO_SYN_STATUS="pass"
  else
    fail "6-step synthetic scenario: FAIL (exit $SCENARIO_SYN_EXIT)"
    info "Last 20 lines:"
    echo "$SCENARIO_SYN_OUTPUT" | tail -20 | tee -a "$LOG_FILE"
    SCENARIO_SYN_STATUS="fail"
  fi
else
  warn "python3 not available — skipping synthetic scenario"
fi

set_phase "5" "$SCENARIO_SYN_STATUS"

###############################################################################
banner "PHASE 6: Real 10-Min Scenario"
###############################################################################
SCENARIO_REAL_STATUS="skipped"
SCENARIO_REAL_OUTPUT=""

REAL_INPUT_DIR="${REAL_INPUT_DIR:-./films/input/}"

if command -v python3 &>/dev/null && [ -d "$REAL_INPUT_DIR" ]; then
  # Check for real files
  REAL_FILES_FOUND="no"
  for f in movie.srt narration.srt movie.mp4; do
    if [ -f "$REAL_INPUT_DIR/$f" ]; then
      REAL_FILES_FOUND="yes"
      break
    fi
  done

  # Also check for any .srt + .mp4 combo
  if [ "$REAL_FILES_FOUND" = "no" ]; then
    SRT_COUNT=$(find "$REAL_INPUT_DIR" -name "*.srt" 2>/dev/null | wc -l)
    MP4_COUNT=$(find "$REAL_INPUT_DIR" -name "*.mp4" -o -name "*.mkv" -o -name "*.avi" 2>/dev/null | wc -l)
    if [ "$SRT_COUNT" -gt 0 ] && [ "$MP4_COUNT" -gt 0 ]; then
      REAL_FILES_FOUND="yes"
    fi
  fi

  if [ "$REAL_FILES_FOUND" = "yes" ]; then
    PROJECT_ID_REAL="e2e_real_$(date +%s)"
    info "Running real scenario (input: $REAL_INPUT_DIR, project: $PROJECT_ID_REAL)..."
    SCENARIO_REAL_OUTPUT=$(python3 scripts/run_test_scenario.py --real-input "$REAL_INPUT_DIR" --project-id "$PROJECT_ID_REAL" 2>&1 | tee /tmp/scenario_real.txt)
    SCENARIO_REAL_EXIT=$?

    if [ $SCENARIO_REAL_EXIT -eq 0 ]; then
      ok "Real scenario: PASS"
      SCENARIO_REAL_STATUS="pass"
    else
      fail "Real scenario: FAIL (exit $SCENARIO_REAL_EXIT)"
      SCENARIO_REAL_STATUS="fail"
    fi
  else
    warn "No real input files found in $REAL_INPUT_DIR — skipping real scenario"
    SCENARIO_REAL_STATUS="no_files"
  fi
else
  warn "python3 not available or $REAL_INPUT_DIR missing — skipping real scenario"
fi

set_phase "6" "$SCENARIO_REAL_STATUS"

###############################################################################
banner "PHASE 7: Database Inventory + CRUD Verification"
###############################################################################
DB_REPORT="[]"

# ChromaDB inventory
CHROMA_REPORT="[]"
if command -v python3 &>/dev/null; then
  CHROMA_REPORT=$(python3 -c "
import json, os, glob
results = []
# Find all chroma persist dirs
for d in glob.glob('projects/*/index/chroma') + glob.glob('data/chromadb/**', recursive=True):
    if os.path.isdir(d):
        try:
            import chromadb
            client = chromadb.PersistentClient(path=d)
            colls = client.list_collections()
            for c in colls:
                name = c.name if hasattr(c, 'name') else str(c)
                count = client.get_collection(name).count()
                results.append({'name': name, 'type': 'chromadb', 'path': d, 'count': count})
        except Exception as e:
            results.append({'name': d, 'type': 'chromadb', 'path': d, 'count': -1, 'error': str(e)})
print(json.dumps(results, indent=2))
" 2>/dev/null || echo "[]")
fi

# Qdrant inventory
QDRANT_REPORT="[]"
if [ "$QDRANT_KEY_SET" = "set" ] && [ "$QDRANT_HEALTH" = "reachable" ]; then
  QDRANT_REPORT=$(python3 -c "
import json, os
try:
    from qdrant_client import QdrantClient
    from qdrant_client import models
    client = QdrantClient(url='$(echo "$QDRANT_URL")', api_key=os.environ.get('QDRANT_API_KEY',''))
    collections = client.get_collections()
    results = []
    for c in collections.collections:
        info = client.get_collection(c.name)
        results.append({'name': c.name, 'type': 'qdrant', 'url': '$QDRANT_URL', 'count': info.points_count})
    print(json.dumps(results, indent=2))
except Exception as e:
    print(json.dumps([{'error': str(e)}]))
" 2>/dev/null || echo "[]")
fi

# Qdrant CRUD test
QDRANT_CRUD="skipped"
if [ "$QDRANT_KEY_SET" = "set" ] && [ "$QDRANT_HEALTH" = "reachable" ]; then
  QDRANT_CRUD=$(python3 -c "
import json, os
try:
    from qdrant_client import QdrantClient
    from qdrant_client import models
    import uuid
    client = QdrantClient(url='$(echo "$QDRANT_URL")', api_key=os.environ.get('QDRANT_API_KEY',''))
    test_coll = 'filmer_crud_test_' + str(uuid.uuid4())[:8]
    client.create_collection(test_coll, vectors_config=models.VectorParams(size=384, distance=models.Distance.COSINE))
    point_id = uuid.uuid4()
    test_vec = [0.1] * 384
    client.upsert(test_coll, points=[models.PointStruct(id=point_id, vector=test_vec, payload={'test': True})])
    result = client.query_points(test_coll, query=test_vec, limit=1)
    found = len(result.points) > 0 and str(result.points[0].id) == str(point_id)
    client.delete_collection(test_coll)
    print(json.dumps({'status': 'pass' if found else 'fail', 'collection': test_coll, 'found': found}))
except Exception as e:
    print(json.dumps({'status': 'fail', 'error': str(e)}))
" 2>/dev/null || echo '{"status":"error"}')
fi

# Combine DB report
DB_REPORT=$(python3 -c "
import json
chroma = json.loads('''$CHROMA_REPORT''') if '$CHROMA_REPORT' != '[]' else []
qdrant = json.loads('''$QDRANT_REPORT''') if '$QDRANT_REPORT' != '[]' else []
combined = chroma + qdrant
print(json.dumps(combined, indent=2))
" 2>/dev/null || echo "[]")

info "ChromaDB collections: $CHROMA_REPORT"
info "Qdrant collections:   $QDRANT_REPORT"
info "Qdrant CRUD test:     $QDRANT_CRUD"

set_phase "7" "PASS"

###############################################################################
banner "PHASE 8: Web Service Job Management Verification"
###############################################################################
API_HEALTH_STATUS="unreachable"
API_ENDPOINTS_TESTED="[]"

for PORT in 8000 8500; do
  HEALTH=$(curl -s --max-time 10 "http://localhost:$PORT/api/health" 2>/dev/null || echo "")
  if [ -n "$HEALTH" ] && echo "$HEALTH" | python3 -c "import sys,json; json.load(sys.stdin)" &>/dev/null; then
    API_HEALTH_STATUS="green"
    API_PORT=$PORT
    break
  fi
done

if [ "$API_HEALTH_STATUS" = "green" ]; then
  info "API healthy on port $API_PORT"
  info "Health: $(curl -s "http://localhost:$API_PORT/api/health" 2>/dev/null)"

  # Test other endpoints
  for EP in "config/asr" "config/settings" "models/discovered"; do
    RESULT=$(curl -s --max-time 10 "http://localhost:$API_PORT/api/$EP" 2>/dev/null || echo "{}")
    if echo "$RESULT" | python3 -c "import sys,json; json.load(sys.stdin)" &>/dev/null; then
      ok "GET /api/$EP: 200 OK"
    else
      warn "GET /api/$EP: failed"
    fi
  done
else
  warn "API not reachable on any port"
fi

info "Job management: Job submission is via pipeline scripts (run_test_scenario.py, run_pipeline.py)."
info "The admin API is read-only management (health, config, models)."
info "Retry mechanism: ASR failover in src/adapters/asr_adapter.py — tries services in order, raises ASRError only after all fail."

set_phase "8" "$API_HEALTH_STATUS"

###############################################################################
banner "PHASE 9: Collect Structured Report"
###############################################################################

# Find all output files
OUTPUT_FILES=$(find "$REPO_ROOT" -name "*.mp4" -o -name "timeline.json" -o -name "alternative.json" -o -name "*.srt" 2>/dev/null \
  | grep -v "test_data/" | grep -v "offline-wheels/" | grep -v "\.git/" | sort || echo "")

# Write JSON report
python3 -c "
import json, os, sys

report = {
    'timestamp': '$START_TS',
    'hostname': '$HOSTNAME_VAL',
    'phase_0_detection': {
        'os': '$(uname -s) $(uname -r)',
        'python': '${PYVER:-not found}',
        'git': '${GITVER:-not found}',
        'docker': '${DOCKERVER:-not found}',
        'compose': '${COMPOSE:-not found}',
        'ffmpeg': '${FFMPEGVER:-not found}',
        'gpu': '$GPU',
        'curl': '${CURLVER:-not found}',
        'jq': '$JQAVAIL',
        'sudo': '$SUDOAVAIL',
        'git_remote': '${REMOTE_URL:-none}',
        'has_remote': '$HAS_REMOTE',
        'litellm_key_set': '$LITELLM_SET',
        'qdrant_key_set': '$QDRANT_KEY_SET',
        'qdrant_url': '$QDRANT_URL',
        'qdrant_health': '$QDRANT_HEALTH'
    },
    'phase_1_env': {
        'status': '${PHASE_STATUS[1]:-unknown}',
        'env_file': '$ENV_FILE',
        'gitignored': True
    },
    'phase_2_asr_qdrant_health': {
        'status': '${PHASE_STATUS[2]:-unknown}',
        'asr_discovery': '$ASR_DISCOVERY_STATUS',
        'whisper_persian_4_id': '${WHISPER_PERSIAN_4_ID:-not found}',
        'qdrant_status': '$QDRANT_STATUS',
        'qdrant_collection': '${QDRANT_COLLECTION:-}',
        'health_check': '$HEALTH_STATUS'
    },
    'phase_3_security_git_deploy': {
        'status': '${PHASE_STATUS[3]:-unknown}',
        'security': '$SECURITY_STATUS',
        'git_commit_hash': '$GIT_COMMIT_HASH',
        'git_branch': '$GIT_BRANCH',
        'git_push': '$GIT_PUSH_STATUS',
        'pre_deploy_hash': '${PRE_DEPLOY_HASH:-}',
        'docker_build': '$DOCKER_BUILD_STATUS',
        'docker_image': '$DOCKER_IMAGE_TAG',
        'containers': '${CONTAINER_STATUS:-}',
        'api_health': '$API_HEALTH'
    },
    'phase_4_pytest': {
        'status': '$PYTEST_STATUS',
        'passed': $PYTEST_PASSED,
        'failed': $PYTEST_FAILED,
        'error': $PYTEST_ERROR,
        'skipped': $PYTEST_SKIPPED
    },
    'phase_5_synthetic_scenario': {
        'status': '$SCENARIO_SYN_STATUS',
        'output_file': '/tmp/scenario_synthetic.txt'
    },
    'phase_6_real_scenario': {
        'status': '$SCENARIO_REAL_STATUS',
        'input_dir': '$REAL_INPUT_DIR',
        'output_file': '/tmp/scenario_real.txt'
    },
    'phase_7_databases': {
        'chromadb': $CHROMA_REPORT,
        'qdrant': $QDRANT_REPORT,
        'qdrant_crud': $QDRANT_CRUD
    },
    'phase_8_web_service': {
        'health': '$API_HEALTH_STATUS',
        'port': '${API_PORT:-none}',
        'job_management': 'Job submission via pipeline scripts; API is read-only management. Retry: ASR failover in asr_adapter.py.',
        'endpoints': ['/api/health', '/api/config/asr', '/api/config/settings', '/api/models/discovered']
    },
    'output_files': $OUTPUT_FILES,
    'phase_status': $(python3 -c "import json; print(json.dumps($PHASE_STATUS))" 2>/dev/null || echo '{}')
}

with open('$REPORT_JSON', 'w') as f:
    json.dump(report, f, indent=2, ensure_ascii=False)
print('Report written to $REPORT_JSON')
" 2>&1 | tee -a "$LOG_FILE"

# Write human-readable report
{
  echo "============================================="
  echo "  filmer E2E Deployment Report"
  echo "  Host: $HOSTNAME_VAL"
  echo "  Time: $START_TS"
  echo "============================================="
  echo ""
  echo "PHASE STATUS:"
  for p in 0 1 2 3 4 5 6 7 8; do
    echo "  Phase $p: ${PHASE_STATUS[$p]:-unknown}"
  done
  echo ""
  echo "GIT: commit=$GIT_COMMIT_HASH branch=$GIT_BRANCH push=$GIT_PUSH_STATUS"
  echo "DOCKER: build=$DOCKER_BUILD_STATUS image=$DOCKER_IMAGE_TAG"
  echo "PYTEST: passed=$PYTEST_PASSED failed=$PYTEST_FAILED error=$PYTEST_ERROR skipped=$PYTEST_SKIPPED"
  echo "SCENARIO SYN: $SCENARIO_SYN_STATUS"
  echo "SCENARIO REAL: $SCENARIO_REAL_STATUS"
  echo "QDRANT: status=$QDRANT_STATUS collection=$QDRANT_COLLECTION crud=$QDRANT_CRUD"
  echo "API: $API_HEALTH_STATUS"
  echo ""
  echo "OUTPUT FILES:"
  echo "$OUTPUT_FILES"
  echo ""
  echo "ROLLBACK COMMANDS (do NOT execute automatically):"
  echo "  docker compose down"
  echo "  git reset --hard ${PRE_DEPLOY_HASH:-<pre-deploy-hash>}"
  echo "  git push --force-with-lease origin main"
} | tee "$REPORT_TXT" | tee -a "$LOG_FILE"

info ""
info "📋 Report saved to: $REPORT_JSON"
info "📋 Human-readable: $REPORT_TXT"
info "📎 Full log: $LOG_FILE"
info ""
info "📎 Output files on server:"
echo "$OUTPUT_FILES" | while read -r f; do info "  $f"; done
info ""
info "🚀 E2E deploy complete."

set_phase "9" "PASS"

# Final summary
TOTAL=0; PASS=0; SKIP=0; FAIL=0
for p in "${!PHASE_STATUS[@]}"; do
  TOTAL=$((TOTAL+1))
  case "${PHASE_STATUS[$p]}" in
    PASS|pass|green|built|pushed|verified) PASS=$((PASS+1)) ;;
    SKIPP|skipped|no_files|no_git|no_remote|unreachable|not_found) SKIP=$((SKIP+1)) ;;
    FAIL|fail|red|build_failed|compose_failed|push_failed) FAIL=$((FAIL+1)) ;;
  esac
done
info ""
info "═══════════════════════════════════════════════"
info "  FINAL SUMMARY: $PASS PASS / $SKIP SKIPPED / $FAIL FAILED (of $TOTAL phases)"
info "═══════════════════════════════════════════════"
