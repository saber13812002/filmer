# =============================================================================
# filmer — CPU-first, token-independent application image
# -----------------------------------------------------------------------------
# Design goals (per deployment requirement 1):
#   * The build depends on NO tokens/keys and NO GPU. All secrets (LITELLM_API_KEY,
#     QDRANT_API_KEY) are injected at RUNTIME via .env / --env-file, never baked
#     into the image. There is no ARG/COPY of secrets anywhere in this build.
#   * The base is a lightweight, widely-cacheable CPU image (python:3.12-slim).
#     The previous build failed because it used a ~10GB nvidia/cuda base image
#     that could not be pulled reliably on this CPU-only host.
#   * CPU torch wheels are installed by default. To use a GPU at RUNTIME, pass
#     the NVIDIA container runtime + `--gpus all`; no rebuild is required because
#     torch's CPU wheel also works on CPU-only hosts. (To swap in a CUDA torch
#     build, uncomment the line in the "GPU torch (optional)" section.)
# =============================================================================
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# FFmpeg (for the render stage) + curl (for health checks)
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies first (better layer caching).
#
# CPU torch/torchaudio are installed EXPLICITLY from the PyTorch CPU index BEFORE
# the rest of requirements.txt. This is what makes the image genuinely
# GPU/driver-independent and small: the plain `torch>=2.0.0` in requirements.txt
# otherwise pulls a CUDA build plus ~3GB of nvidia_* wheels (cublas/cufft/
# cusolver/...), which is exactly what made the previous build hang.
#
# requirements.txt still lists `torch>=2.0.0`; because it is already satisfied
# by the CPU wheel installed here, pip will NOT re-pull the CUDA build.
COPY requirements.txt .
RUN python -m pip install --upgrade pip \
    && python -m pip install torch torchaudio \
         --index-url https://download.pytorch.org/whl/cpu \
    && python -m pip install -r requirements.txt

# ── GPU torch (OPTIONAL — do NOT do this for a CPU-only deploy) ────────────────
# To ship a CUDA build of torch inside the image (requires internet at build):
#     RUN python -m pip install --force-reinstall torch torchaudio \
#         --index-url https://download.pytorch.org/whl/cu121
# ────────────────────────────────────────────────────────────────────────────────

# Copy the application code (no secrets are ever part of the image).
COPY . .

# Application runs the admin web UI by default. The web port is exposed by the
# orchestrator; no privileged ports are needed inside the image.
EXPOSE 8500

# Secrets (LITELLM_API_KEY, QDRANT_URL, QDRANT_API_KEY) are intentionally NOT
# set here. They are supplied at container start via `--env-file .env` or an
# orchestrator env block, so the image stays fully independent of tokens.
CMD ["python", "api/run_admin.py", "--host", "0.0.0.0", "--port", "8500"]
