#!/usr/bin/env python
"""Launcher for the Filmer Administration UI.

Starts the FastAPI admin app (``api.app:app``) with uvicorn and prints a
banner with the URL. The app does NOT require the API key to boot; set
``LITELLM_API_KEY`` (or the env named by your primary service's
``api_key_env``) before running so the Health Check / Discover endpoints can
go GREEN.

Usage (from the repo root):
    python api/run_admin.py
    python api/run_admin.py --port 8500 --host 0.0.0.0
    python api/run_admin.py --port 9000
"""

import argparse
import os
import sys
from pathlib import Path

# Make the repo root importable so `api.app` and `src.*` resolve when the
# script is run directly from any working directory.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the Filmer Administration UI (FastAPI + uvicorn)."
    )
    parser.add_argument("--host", default="0.0.0.0",
                        help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("ADMIN_PORT", "8500")),
                        help="Bind port (default: $ADMIN_PORT or 8500)")
    parser.add_argument("--reload", action="store_true",
                        help="Enable auto-reload (dev only)")
    args = parser.parse_args()

    try:
        import uvicorn  # noqa: WPS433 (lazy so the banner prints even w/o uvicorn)
    except ImportError:
        print("ERROR: uvicorn is not installed. Run:  pip install 'uvicorn[standard]>=0.23.0'")
        return 1

    url = f"http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.port}/"
    banner = "=" * 64
    print(banner)
    print("  Filmer Administration UI")
    print(f"  →  {url}")
    print("  Tabs: ASR Services | Key Settings | Health Check")
    print("  Note: set LITELLM_API_KEY in the environment for live GREEN results.")
    print(banner)

    uvicorn.run(
        "api.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
