#!/usr/bin/env python
"""Discover ASR models available on the LiteLLM AI Gateway.

For every enabled service in the ASR config, this script calls
``GET {base_url}/models`` and prints:

  1. The full raw model list (id + mode).
  2. A filtered list of ASR-relevant models (mode == "transcription" or the
     model id matches asr/ismc/whisper/persian/fa).
  3. Any model that looks like **Whisper Persian 4** is highlighted as
     "CANDIDATE for backup: <id>" — copy that id into the config file's
     backup ``model`` field.

Exit code: 0 if at least one service returned a 200 model list, else 1.

Usage (on the server, with the key exported):
    python scripts/discover_asr_models.py
    python scripts/discover_asr_models.py --base-url http://172.30.0.133:4000/v1
    python scripts/discover_asr_models.py --config config/asr.json

Security: the API key is read from the ``LITELLM_API_KEY`` environment
variable (or the per-service ``api_key_env``), optionally overridden with
``--api-key``. It is never written to disk.
"""

import argparse
import os
import re
import sys
from pathlib import Path

# Allow running directly from a checkout: make repo root importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

from src.adapters.asr_adapter import (  # noqa: E402
    ASRConfigError,
    load_asr_config,
)

# Same heuristics as the adapter (kept local so the script is standalone-ish).
_ASR_NAME_RE = re.compile(r"asr|ismc|whisper|persian|\bfa\b", re.IGNORECASE)
_WHISPER_FA4_RE = re.compile(
    r"whisper.*(\bfa\b|persian|4|v4)|(\bfa\b|persian).*whisper",
    re.IGNORECASE,
)

LINE = "=" * 70


def _model_id(model: dict) -> str:
    return str(model.get("id") or model.get("name") or "<unknown>")


def _is_asr_model(model: dict) -> bool:
    mode = str(model.get("mode") or "").lower()
    if mode == "transcription":
        return True
    return bool(_ASR_NAME_RE.search(_model_id(model)))


def _is_whisper_fa4(model: dict) -> bool:
    return bool(_WHISPER_FA4_RE.search(_model_id(model)))


def discover_service(svc, api_key_override: str, base_url_override: str):
    """Query one service; returns (ok: bool, models: list, detail: str)."""
    url = (base_url_override or svc.base_url).rstrip("/") + "/models"
    key = api_key_override or os.environ.get(svc.api_key_env, "").strip()
    if not key:
        return False, [], (
            f"no API key (env '{svc.api_key_env}' not set / --api-key not given)"
        )
    try:
        resp = requests.get(url, headers={"Authorization": f"Bearer {key}"},
                            timeout=svc.timeout)
    except requests.exceptions.RequestException as e:
        return False, [], f"network error: {e.__class__.__name__}: {e}"
    if resp.status_code == 401:
        return False, [], "auth failed (401 Unauthorized) — check the key"
    if resp.status_code != 200:
        return False, [], f"HTTP {resp.status_code}: {resp.text[:200]}"
    try:
        data = resp.json()
    except ValueError:
        return False, [], "response was not valid JSON"
    models = data.get("data") if isinstance(data, dict) else data
    if not isinstance(models, list):
        return False, [], "unexpected response shape (no model list)"
    return True, models, f"{len(models)} models"


def print_service_report(svc_name: str, base_url: str, ok: bool,
                         models: list, detail: str) -> bool:
    """Pretty-print one service's discovery result. Returns True if OK."""
    status = "PASS" if ok else "FAIL"
    icon = "🟢" if ok else "🔴"
    print()
    print(LINE)
    print(f"{icon} [{status}] service: {svc_name}   (base_url: {base_url})")
    print(f"   detail: {detail}")
    if not ok or not models:
        return ok

    # Full raw list.
    print(f"\n   Full model list ({len(models)}):")
    for m in models:
        if isinstance(m, dict):
            print(f"     - {_model_id(m):<40} mode={m.get('mode')}")

    # Filtered ASR-relevant list.
    asr_models = [m for m in models
                  if isinstance(m, dict) and _is_asr_model(m)]
    print(f"\n   ASR-relevant models ({len(asr_models)}):")
    if not asr_models:
        print("     (none)")
    for m in asr_models:
        print(f"     - {_model_id(m):<40} mode={m.get('mode')}")
        if _is_whisper_fa4(m):
            print(f"        ⭐ CANDIDATE for backup (Whisper Persian 4): "
                  f"{_model_id(m)}")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Discover ASR models on the LiteLLM AI Gateway.")
    parser.add_argument("--config", default="config/asr.json",
                        help="Path to ASR config JSON (default: config/asr.json)")
    parser.add_argument("--api-key", default=None,
                        help="Override the API key (else read from env "
                             "LITELLM_API_KEY or each service's api_key_env)")
    parser.add_argument("--base-url", default=None,
                        help="Override the base URL for all services "
                             "(e.g. https://ai.ismc.ir/api/v1)")
    args = parser.parse_args()

    # Resolve config path relative to repo root if not found in CWD.
    config_path = Path(args.config)
    if not config_path.exists():
        repo_root = Path(__file__).resolve().parent.parent
        candidate = repo_root / args.config
        if candidate.exists():
            config_path = candidate

    print(LINE)
    print("ASR model discovery — LiteLLM AI Gateway")
    print(LINE)

    try:
        services = load_asr_config(config_path)
    except ASRConfigError as e:
        print(f"\n❌ Config error: {e}", file=sys.stderr)
        return 1

    enabled = [s for s in services if s.enabled]
    if not enabled:
        print("\n❌ No enabled services in the config.", file=sys.stderr)
        return 1

    any_ok = False
    for svc in enabled:
        base_url = args.base_url or svc.base_url
        ok, models, detail = discover_service(svc, args.api_key, args.base_url)
        any_ok = print_service_report(svc.name, base_url, ok, models, detail) or any_ok

    print()
    print(LINE)
    if any_ok:
        print("Summary: at least one service reachable. Use the ⭐ candidate "
              "id above to fill the backup 'model' field in config/asr.json.")
        return 0
    print("Summary: NO service reachable. Check the API key, base URL, and "
          "network access.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
