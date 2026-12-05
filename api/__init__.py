"""Administration Web API layer for the filer project.

This package hosts a small FastAPI application that powers the offline,
no-build-step administration UI (see ``api/static/``). It exposes:

  * ``/api/health``            — live ASR gateway health (green/red) per service
  * ``/api/config/asr``        — read / write the ordered ASR failover chain
  * ``/api/config/settings``   — read / write key pipeline settings
  * ``/api/models/discovered`` — ASR-relevant models discovered on the gateway

Security model:
  The API key is **never** stored on disk or returned to the client. It is
  read from the environment variable named by each service's ``api_key_env``
  field (default ``LITELLM_API_KEY``). Anywhere a key might surface it is
  masked (see :func:`api.app._mask_key`) — e.g. ``sk-…cdef``.

Run it with:
    python api/run_admin.py            # serves http://localhost:8500/
"""

__all__ = ["app"]

# Lazily import the app so that importing the package (e.g. for its models)
# does not require the optional `fastapi`/`uvicorn` dependencies to be
# installed. The launcher (api/run_admin.py) imports `api.app` explicitly.
from .app import app  # noqa: F401
