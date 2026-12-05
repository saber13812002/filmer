#!/usr/bin/env python3
"""Standalone Qdrant collection setup + connectivity-verification script.

Run this on the server to:
  * Read connection settings from ``config/qdrant.json``.
  * Read the API key from the ``QDRANT_API_KEY`` env var (NEVER hardcoded).
  * Ensure the target collection exists (create it if missing).
  * Run a REAL verification: upsert one deterministic test point, query it
    back, confirm it round-trips, then delete the test point.
  * Print a masked summary (URL, collection name, point count, status).

Usage:
    python scripts/setup_qdrant_collection.py
    python scripts/setup_qdrant_collection.py --collection filmer_subtitles
    python scripts/setup_qdrant_collection.py --dry-run
    python scripts/setup_qdrant_collection.py --keep-test-point

The API key is read ONLY from the env var named in the config's
``api_key_env`` field (default ``QDRANT_API_KEY``). It is never written to
any file and never printed in full — only a masked form is ever shown.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


# ──────────────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────────────

DEFAULT_CONFIG_PATH = "config/qdrant.json"
DEFAULT_COLLECTION = "filmer_subtitles"
DEFAULT_EMBEDDING_DIM = 384
DEFAULT_URL = "http://localhost:6333"
DEFAULT_API_KEY_ENV = "QDRANT_API_KEY"
TEST_POINT_ID = 0
TEST_TEXT = "filmer qdrant connectivity test"


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def mask_secret(value: str) -> str:
    """Mask a secret, keeping first 3 and last 4 chars. Never prints full value."""
    if not value:
        return "(not set)"
    value = str(value).strip()
    if len(value) <= 7:
        return "****"
    return f"{value[:3]}...{value[-4:]}"


def load_config(config_path: str) -> dict:
    """Load and return the Qdrant config JSON. Exits with a clear error on failure."""
    path = Path(config_path)
    if not path.exists():
        print(f"ERROR: Config file not found: {config_path}", file=sys.stderr)
        print("  Create it or pass --config /path/to/qdrant.json", file=sys.stderr)
        sys.exit(1)
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        print(f"ERROR: Config file is not valid JSON: {config_path}", file=sys.stderr)
        print(f"  {e}", file=sys.stderr)
        sys.exit(1)
    return cfg


def get_api_key(cfg: dict) -> str:
    """Read the API key from the env var named in the config. Never hardcoded."""
    api_key_env = cfg.get("api_key_env", DEFAULT_API_KEY_ENV)
    api_key = os.environ.get(api_key_env, "").strip()
    if not api_key:
        print(f"ERROR: Environment variable '{api_key_env}' is not set or empty.", file=sys.stderr)
        print(f"  Set it first, e.g.:", file=sys.stderr)
        print(f"    export {api_key_env}=\"<your-qdrant-api-key>\"", file=sys.stderr)
        print("  (The key is NEVER stored in any file — only in the env var.)", file=sys.stderr)
        sys.exit(1)
    return api_key


def get_qdrant_client(url: str, api_key: str):
    """Import qdrant_client and connect. Exits with a clear error on ImportError."""
    try:
        from qdrant_client import QdrantClient
        from qdrant_client import models
    except ImportError:
        print("ERROR: qdrant-client is not installed.", file=sys.stderr)
        print("  Install it with:  pip install qdrant-client", file=sys.stderr)
        sys.exit(1)

    try:
        client = QdrantClient(url=url, api_key=api_key)
    except Exception as e:
        _fail(f"Failed to connect to Qdrant at {url} (key={mask_secret(api_key)}): {e}")
    return client, models


def make_test_vector(dim: int) -> list[float]:
    """Generate a deterministic ``dim``-float test vector.

    Uses numpy with a fixed seed if available, otherwise a hand-built
    deterministic list of floats. Does NOT require sentence-transformers.
    """
    try:
        import numpy as np
        rng = np.random.RandomState(42)
        vec = rng.rand(dim).astype(np.float32)
        # Normalize to unit length (cosine distance expects unit vectors).
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        return [float(x) for x in vec]
    except ImportError:
        # Hand-built deterministic vector: sin-based, then normalized.
        import math
        raw = [math.sin((i + 1) * 0.7) * 0.01 for i in range(dim)]
        norm = math.sqrt(sum(x * x for x in raw))
        if norm > 0:
            raw = [x / norm for x in raw]
        return raw


def _fail(message: str) -> None:
    """Print a clean error (with any key masked) and exit non-zero."""
    print(f"\n❌ {message}", file=sys.stderr)
    sys.exit(1)


def scrub_key(message: str, api_key: str) -> str:
    """Defensively replace any accidental raw-key occurrence with its masked form."""
    if api_key and api_key in message:
        message = message.replace(api_key, mask_secret(api_key))
    return message


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Set up and verify a Qdrant collection for the filmer project.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python scripts/setup_qdrant_collection.py\n"
            "  python scripts/setup_qdrant_collection.py --collection filmer_subtitles\n"
            "  python scripts/setup_qdrant_collection.py --dry-run\n"
            "  python scripts/setup_qdrant_collection.py --keep-test-point\n"
        ),
    )
    parser.add_argument(
        "--collection",
        default=DEFAULT_COLLECTION,
        help=f"Collection name (default: {DEFAULT_COLLECTION})",
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to Qdrant config JSON (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--keep-test-point",
        action="store_true",
        help="Do NOT delete the test point after verification (debugging aid).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Connect + check collection existence, print what WOULD be done, "
             "without upserting or deleting anything.",
    )
    args = parser.parse_args()

    # ── Load config ────────────────────────────────────────────────────────────
    cfg = load_config(args.config)
    url = (cfg.get("url") or DEFAULT_URL).strip()
    dim = int(cfg.get("embedding_dim", DEFAULT_EMBEDDING_DIM))
    collection_prefix = cfg.get("collection_prefix", "filmer")
    # Collection name: from CLI arg, or prefix + "_subtitles".
    collection = args.collection
    if collection == DEFAULT_COLLECTION and collection_prefix != "filmer":
        # If the prefix differs from the default and the user didn't override
        # the collection, derive it from the prefix.
        collection = f"{collection_prefix}_subtitles"
    distance_name = (cfg.get("distance", "Cosine")).strip()
    replication_factor = int(cfg.get("replication_factor", 1))
    write_factor = int(cfg.get("write_factor", 1))

    api_key = get_api_key(cfg)

    print()
    print("╔══════════════════════════════════════════════════════════╗")
    print("║   Qdrant Collection Setup + Verification               ║")
    print("╚══════════════════════════════════════════════════════════╝")
    print()
    print(f"  URL              : {url}")
    print(f"  API key          : {mask_secret(api_key)}  (from env)")
    print(f"  Collection       : {collection}")
    print(f"  Embedding dim    : {dim}")
    print(f"  Distance         : {distance_name}")
    print(f"  Replication fact : {replication_factor}")
    print(f"  Write factor     : {write_factor}")
    if args.dry_run:
        print(f"  Mode             : DRY-RUN (no writes)")
    print()

    # ── Connect ────────────────────────────────────────────────────────────────
    client, models = get_qdrant_client(url, api_key)
    ok("Connected to Qdrant.")

    try:
        # ── Check / create collection ──────────────────────────────────────────
        exists = client.collection_exists(collection)
        if exists:
            ok(f"Collection '{collection}' already exists.")
        else:
            if args.dry_run:
                info(f"DRY-RUN: WOULD create collection '{collection}' with "
                     f"{dim}-dim vectors, distance={distance_name}, "
                     f"replication_factor={replication_factor}, write_factor={write_factor}.")
            else:
                info(f"Creating collection '{collection}' ({dim}-dim, distance={distance_name}) ...")
                # Map distance name to models enum.
                distance_enum = getattr(models.Distance, distance_name.upper(), models.Distance.COSINE)
                client.create_collection(
                    collection_name=collection,
                    vectors_config=models.VectorParams(
                        size=dim,
                        distance=distance_enum,
                    ),
                    replication_factor=replication_factor,
                    write_factor=write_factor,
                )
                ok(f"Collection '{collection}' created.")

        if args.dry_run:
            # Dry-run: count points, then stop.
            try:
                count_info = client.count(collection_name=collection, exact=True)
                count = int(getattr(count_info, "count", 0))
            except Exception:
                count = -1
            print()
            print("  ── DRY-RUN SUMMARY ──────────────────────────────────────")
            print(f"  Collection '{collection}' exists: {'yes' if exists else 'no (would create)'}")
            print(f"  Current point count              : {count}")
            print(f"  WOULD upsert 1 test point (id={TEST_POINT_ID}) with payload "
                  f"{{\"text\": \"{TEST_TEXT}\", \"created\": <timestamp>}}")
            print(f"  WOULD query it back and verify the round-trip.")
            print(f"  WOULD delete the test point (cleanup).")
            print(f"  ────────────────────────────────────────────────────────")
            print()
            print("✅ DRY-RUN complete — no writes were performed.")
            return

        # ── Run real verification: upsert 1 test point ────────────────────────
        test_vector = make_test_vector(dim)
        timestamp = datetime.now(timezone.utc).isoformat()

        info(f"Generating deterministic {dim}-dim test vector ...")
        info(f"Upserting test point (id={TEST_POINT_ID}) ...")
        from qdrant_client.models import PointStruct
        client.upsert(
            collection_name=collection,
            points=[
                PointStruct(
                    id=TEST_POINT_ID,
                    vector=test_vector,
                    payload={
                        "text": TEST_TEXT,
                        "created": timestamp,
                        "_test": True,
                    },
                )
            ],
        )
        ok("Upserted 1 test point.")

        # ── Query it back ──────────────────────────────────────────────────────
        info(f"Querying collection '{collection}' for the test vector ...")
        hits = client.query_points(
            collection_name=collection,
            query=test_vector,
            limit=1,
        )
        points = getattr(hits, "points", None) or []
        if not points:
            _fail(f"Verification FAILED — query returned no points. "
                  f"Collection='{collection}', dim={dim}.")
        top = points[0]
        score = getattr(top, "score", None)
        if score is None:
            score = getattr(top, "distance", 0.0)
        top_id = getattr(top, "id", None)
        if str(top_id) != str(TEST_POINT_ID):
            _fail(f"Verification FAILED — expected point id={TEST_POINT_ID} "
                  f"but got id={top_id}.")
        ok(f"Query returned the test point (id={top_id}, score={score:.6f}).")

        print()
        print(f"✅ Collection '{collection}' verified — upserted 1 point, "
              f"query returned it (score={score:.6f}).")

        # ── Cleanup: delete test point ────────────────────────────────────────
        if args.keep_test_point:
            warn(f"Keeping test point (id={TEST_POINT_ID}) — --keep-test-point set.")
        else:
            info(f"Deleting test point (id={TEST_POINT_ID}) to leave no junk ...")
            client.delete(
                collection_name=collection,
                points_selector=models.PointIdsList(points=[TEST_POINT_ID]),
            )
            ok("Test point deleted.")

        # ── Final summary ─────────────────────────────────────────────────────
        try:
            count_info = client.count(collection_name=collection, exact=True)
            final_count = int(getattr(count_info, "count", 0))
        except Exception:
            final_count = -1

        print()
        print("  ── SUMMARY ──────────────────────────────────────────────────")
        print(f"  URL          : {url}")
        print(f"  API key      : {mask_secret(api_key)}")
        print(f"  Collection   : {collection}")
        print(f"  Points       : {final_count} (after cleanup)")
        status = "PASS" if not args.keep_test_point else "PASS (test point kept)"
        print(f"  Status       : ✅ {status}")
        print(f"  ────────────────────────────────────────────────────────────")
        print()

    except SystemExit:
        raise
    except Exception as e:
        msg = scrub_key(str(e), api_key)
        _fail(f"Verification error: {msg}")
    finally:
        # Close the client (idempotent, best-effort).
        close_fn = getattr(client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass


def ok(msg: str) -> None:
    print(f"  \033[0;32m[ OK ]\033[0m {msg}")


def info(msg: str) -> None:
    print(f"  \033[0;36m[INFO]\033[0m {msg}")


def warn(msg: str) -> None:
    print(f"  \033[1;33m[WARN]\033[0m {msg}")


if __name__ == "__main__":
    main()
