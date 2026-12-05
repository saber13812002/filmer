# CUDA-capable base image for GPU acceleration (faster-whisper / torch).
# The plain PyPI torch wheel installed below is a CPU build by default and is
# safe everywhere. To get a real GPU build of torch inside the image, enable
# the CUDA torch install line below (requires internet at build time).
FROM nvidia/cuda:12.1.0-cudnn8-runtime-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive

# Install Python 3.11 + FFmpeg via apt
RUN apt-get update && apt-get install -y \
    python3.11 \
    python3.11-dev \
    python3-pip \
    ffmpeg \
    && ln -sf /usr/bin/python3.11 /usr/local/bin/python \
    && ln -sf /usr/bin/python3.11 /usr/local/bin/python3 \
    && rm -rf /var/lib/apt/lists/*

# Ensure NVIDIA runtime binaries are on PATH
ENV PATH=/usr/local/nvidia/bin:$PATH

# GPU passthrough environment variables (consumed by the NVIDIA container
# runtime; harmless when running on a CPU-only host)
ENV NVIDIA_VISIBLE_DEVICES=all
ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility

ENV PYTHONUNBUFFERED=1

# تنظیم working directory
WORKDIR /app

# کپی requirements و نصب dependencies
COPY requirements.txt .
RUN python3 -m pip install --no-cache-dir --upgrade pip && \
    python3 -m pip install --no-cache-dir -r requirements.txt

# ────────────────────────────────────────────────────────────────────────────
# GPU: for a CUDA build of torch inside the container, replace the CPU wheel
# with the CUDA build. Uncomment (or keep) the line below and pick your
# CUDA version (cu121 matches the base image's CUDA 12.1; use cu118 for 11.8):
#
# RUN python3 -m pip install --no-cache-dir torch torchaudio \
#     --index-url https://download.pytorch.org/whl/cu121
#
# ────────────────────────────────────────────────────────────────────────────

# کپی کد (با .dockerignore فایل‌های پرحجم ignore می‌شوند)
COPY . .

# Default command
CMD ["python", "scripts/run_stage.py", "--help"]
