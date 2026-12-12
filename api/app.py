"""FastAPI application powering the Administration UI.

The app:
  * mounts the static admin UI (``api/static/``) at the site root;
  * serves a small JSON API under ``/api/*`` that wraps the *existing*
    ``src.adapters.asr_adapter`` module (no ASR logic is re-implemented here);
  * reads / writes ``config/asr.json`` and ``config/settings.json`` with
    atomic writes (write-to-temp-then-replace).

Security:
  * The API key is **never** returned to the client. :func:`_mask_key` keeps
    only the first 3 and last 4 characters (e.g. ``sk-…cdef``).
  * The app does **not** require the key to boot. Endpoints that need the key
    (health / discovery) simply report RED / an empty model list when it is
    missing or the gateway is unreachable.

Run:  ``python api/run_admin.py``  →  http://localhost:8500/
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from src.adapters.asr_adapter import (
    ASRAdapter,
    ASRError,
    ASRServiceConfig,
    load_asr_config,
)

from .routes import delivery as delivery_routes
from .routes import jobs as jobs_routes
from .routes import projects as projects_routes

from .models import (
    ASRConfigPayload,
    ASRConfigResponse,
    DiscoveredModelsResponse,
    HealthResponse,
    ServiceHealth,
    SettingsPayload,
    SettingsResponse,
)

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# Paths (resolved relative to the repo root so the app works from any CWD)
# ──────────────────────────────────────────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = REPO_ROOT / "config"
ASR_CONFIG_PATH = CONFIG_DIR / "asr.json"
SETTINGS_CONFIG_PATH = CONFIG_DIR / "settings.json"
STATIC_DIR = Path(__file__).resolve().parent / "static"

DEFAULT_SETTINGS: Dict[str, Any] = {
    "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
    "vector_db": "chromadb",
    "srt_offset": 0.0,
    "max_duration": 180.0,
    "max_scene_repeats": 2,
    "default_language": "fa",
}

# Environment variable that holds the LiteLLM gateway key. We only ever expose
# a *masked* form of its value, never the raw key.
DEFAULT_KEY_ENV = "LITELLM_API_KEY"


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _mask_key(key: str) -> str:
    """Mask an API key, keeping the first 3 and last 4 characters.

    Examples:
        ``abcDEF123456``  → ``abc…3456``
        ``short``         → ```` (nothing is shown for very short keys)

    The raw key is never returned by any endpoint.
    """
    if not key:
        return ""
    key = str(key).strip()
    if len(key) <= 7:
        return "****"
    return f"{key[:3]}…{key[-4:]}"


def _get_key_env() -> str:
    """Best-effort env-var name for the key, from the primary ASR service."""
    try:
        services = load_asr_config(ASR_CONFIG_PATH)
        for svc in services:
            if svc.enabled and svc.api_key_env:
                return svc.api_key_env
    except Exception:  # noqa: BLE001 — fall back to the default name
        pass
    return DEFAULT_KEY_ENV


def _read_json_file(path: Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    """Write JSON atomically: write to a temp file in the same dir, then
    ``os.replace`` (atomic on POSIX and Windows) over the target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_path = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_path, path)
    except Exception:
        # Best-effort cleanup of the temp file if the replace failed.
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _load_settings() -> Dict[str, Any]:
    """Return the settings dict, creating the file with defaults if absent."""
    if SETTINGS_CONFIG_PATH.exists():
        try:
            data = _read_json_file(SETTINGS_CONFIG_PATH)
        except (json.JSONDecodeError, OSError) as e:
            raise HTTPException(status_code=500, detail=f"settings.json unreadable: {e}")
        # Fill any missing keys with defaults (forward-compat).
        merged = dict(DEFAULT_SETTINGS)
        if isinstance(data, dict):
            merged.update(data)
        return merged
    _atomic_write_json(SETTINGS_CONFIG_PATH, dict(DEFAULT_SETTINGS))
    return dict(DEFAULT_SETTINGS)


def _build_adapter() -> ASRAdapter:
    """Build an :class:`ASRAdapter` from the on-disk config (raises on error)."""
    services = load_asr_config(ASR_CONFIG_PATH)
    return ASRAdapter(services)


# ──────────────────────────────────────────────────────────────────────────────
# App
# ──────────────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Filmer Administration API",
    description=(
        "Administration backend for the filer pipeline. Serves the offline "
        "admin UI and a JSON API for ASR service config, key settings, "
        "health checks, and model discovery. The API key is read from the "
        "environment and masked in all responses."
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # local dev only
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Web-flow routers (projects / uploads / async jobs / delivery).
# Mounted before the static UI so /api/* always wins.
app.include_router(projects_routes.router)
app.include_router(jobs_routes.router)
app.include_router(delivery_routes.router)


# ── API routes ────────────────────────────────────────────────────────────────

@app.get("/api/health", response_model=HealthResponse)
def api_health() -> HealthResponse:
    """Live health for every enabled service via ``ASRAdapter.health_check``."""
    try:
        adapter = _build_adapter()
    except Exception as e:  # noqa: BLE001 — report a readable error
        raise HTTPException(status_code=500, detail=f"ASR config error: {e}")

    results: List[ServiceHealth] = []
    for svc in adapter.services:
        if not svc.enabled:
            continue
        hc = adapter.health_check(svc)  # never raises
        results.append(ServiceHealth(
            name=svc.name,
            status=hc.get("status", "red"),
            reachable=bool(hc.get("reachable", False)),
            auth_ok=bool(hc.get("auth_ok", False)),
            models_found=int(hc.get("models_found", 0) or 0),
            detail=str(hc.get("detail", "")),
        ))

    key_env = _get_key_env()
    raw_key = os.environ.get(key_env, "").strip()
    return HealthResponse(
        services=results,
        api_key_set=bool(raw_key),
        api_key_masked=(_mask_key(raw_key) if raw_key else None),
        generated_at=datetime.now(timezone.utc).isoformat(),
    )


@app.get("/api/config/asr", response_model=ASRConfigResponse)
def api_get_asr_config() -> ASRConfigResponse:
    """Return the current ASR failover chain (only ``api_key_env`` names, not keys)."""
    try:
        raw = _read_json_file(ASR_CONFIG_PATH)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"ASR config not found: {ASR_CONFIG_PATH}")
    except (json.JSONDecodeError, OSError) as e:
        raise HTTPException(status_code=500, detail=f"ASR config unreadable: {e}")

    services_raw = raw.get("services") if isinstance(raw, dict) else raw
    try:
        services = [ASRServiceConfig(**s) for s in services_raw]
    except ValidationError as e:
        raise HTTPException(status_code=500, detail=f"Invalid ASR config: {e}")

    return ASRConfigResponse(
        services=services,
        comment=raw.get("_comment") if isinstance(raw, dict) else None,
    )


@app.post("/api/config/asr", response_model=ASRConfigResponse)
def api_set_asr_config(payload: ASRConfigPayload) -> ASRConfigResponse:
    """Validate and atomically write the ASR failover chain back to disk."""
    if not payload.services:
        raise HTTPException(status_code=422, detail="At least one service is required")
    # The Pydantic model has already validated each service as ASRServiceConfig.
    data = payload.as_dict()
    try:
        _atomic_write_json(ASR_CONFIG_PATH, data)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to write ASR config: {e}")
    return ASRConfigResponse(services=payload.services, comment=payload.comment)


@app.get("/api/config/settings", response_model=SettingsResponse)
def api_get_settings() -> SettingsResponse:
    """Return the current key settings (creating the file with defaults if absent)."""
    return SettingsResponse(**_load_settings())


@app.post("/api/config/settings", response_model=SettingsResponse)
def api_set_settings(payload: SettingsPayload) -> SettingsResponse:
    """Merge the provided settings over the current file and write atomically."""
    current = _load_settings()
    update = payload.as_dict()  # only explicitly-set fields
    if not update:
        # Nothing provided → return current settings unchanged.
        return SettingsResponse(**current)
    current.update(update)
    # Normalize max_duration: None or <= 0 means "no duration cap".
    if "max_duration" in current:
        md = current["max_duration"]
        if md is None:
            current["max_duration"] = None
        else:
            try:
                current["max_duration"] = None if float(md) <= 0 else float(md)
            except (TypeError, ValueError):
                current["max_duration"] = DEFAULT_SETTINGS["max_duration"]
    # Normalize the remaining numeric settings to float (skip nulls).
    for num_key in ("srt_offset", "segment_duration_fixed",
                    "similarity_threshold", "light_output_max_mb"):
        if num_key in current and current[num_key] is not None:
            try:
                current[num_key] = float(current[num_key])
            except (TypeError, ValueError):
                current.pop(num_key, None)
    # Normalize the scene-repeat cap to a positive int.
    if "max_scene_repeats" in current:
        try:
            current["max_scene_repeats"] = max(1, int(float(current["max_scene_repeats"])))
        except (TypeError, ValueError):
            current["max_scene_repeats"] = DEFAULT_SETTINGS["max_scene_repeats"]

    # Normalize segment-duration seed to int (or null).
    if "segment_duration_seed" in current and current["segment_duration_seed"] is not None:
        try:
            current["segment_duration_seed"] = int(current["segment_duration_seed"])
        except (TypeError, ValueError):
            current["segment_duration_seed"] = None
    # Segment-duration mode must be a known mode (or null).
    if "segment_duration_mode" in current and current["segment_duration_mode"] is not None:
        if current["segment_duration_mode"] not in (
                "fixed", "random", "subtitle_sync", "agentic_llm"):
            current["segment_duration_mode"] = None
    # ignore_threshold must be a real bool.
    if "ignore_threshold" in current:
        current["ignore_threshold"] = bool(current["ignore_threshold"])
    try:
        _atomic_write_json(SETTINGS_CONFIG_PATH, current)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to write settings: {e}")
    return SettingsResponse(**current)


@app.get("/api/models/discovered", response_model=DiscoveredModelsResponse)
def api_discovered_models() -> DiscoveredModelsResponse:
    """List ASR-relevant models discovered across enabled services.

    Gracefully returns ``{"models": [], "error": "..."}`` when the key is
    missing or the gateway is unreachable.
    """
    try:
        adapter = _build_adapter()
    except Exception as e:  # noqa: BLE001
        return DiscoveredModelsResponse(models=[], error=f"ASR config error: {e}")

    try:
        models = adapter.list_asr_models()
    except ASRError as e:
        return DiscoveredModelsResponse(models=[], error=str(e))
    except Exception as e:  # noqa: BLE001
        return DiscoveredModelsResponse(models=[], error=f"discovery failed: {e}")

    if not models:
        # Distinguish "no key" from "reachable but no ASR models".
        key_env = _get_key_env()
        if not os.environ.get(key_env, "").strip():
            return DiscoveredModelsResponse(
                models=[],
                error=f"no API key (env '{key_env}' not set) — set it and retry",
            )
        return DiscoveredModelsResponse(
            models=[],
            error="gateway unreachable or no ASR-relevant models returned",
        )
    return DiscoveredModelsResponse(models=models)


# ── Startup note ──────────────────────────────────────────────────────────────

@app.on_event("startup")
def _startup_note() -> None:
    key_env = _get_key_env()
    has_key = bool(os.environ.get(key_env, "").strip())
    logger.info(
        "Filmer Administration API ready. API key from env '%s': %s. "
        "The app boots without the key; health/discovery report RED/empty "
        "until the key is set and the gateway is reachable.",
        key_env,
        "SET (masked)" if has_key else "NOT SET",
    )


# ── Static UI (mounted last so /api/* routes take precedence) ─────────────────

if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
else:  # pragma: no cover — static dir should always exist
    logger.warning("Static UI directory not found: %s", STATIC_DIR)


if __name__ == "__main__":  # pragma: no cover
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8500)
