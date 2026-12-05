# Qdrant Setup & Verification

## The Qdrant Instance

| Property | Value |
|---|---|
| **URL** | `http://172.20.1.53:6333` |
| **API Key** | `a3f8...f9a0` *(masked — never stored in any file)* |
| **Embedding Model** | `sentence-transformers/all-MiniLM-L6-v2` |
| **Vector Dimension** | 384 |
| **Distance** | Cosine |

## Configuration

The Qdrant connection is configured in [`config/qdrant.json`](config/qdrant.json):

```json
{
  "url": "http://172.20.1.53:6333",
  "api_key_env": "QDRANT_API_KEY",
  "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
  "embedding_dim": 384,
  "collection_prefix": "filmer",
  "distance": "Cosine",
  "replication_factor": 1,
  "write_factor": 1
}
```

> The API key is **never** stored in this file. It is read from the
> environment variable named by `api_key_env` (default `QDRANT_API_KEY`).

## Setting the API Key

The API key must be provided via the `QDRANT_API_KEY` environment variable:

```bash
# Linux / macOS
export QDRANT_API_KEY="<your-qdrant-api-key>"

# Windows (cmd)
set QDRANT_API_KEY=<your-qdrant-api-key>

# Windows (PowerShell)
$env:QDRANT_API_KEY = "<your-qdrant-api-key>"
```

**Security note:** The key is never stored in any file, config, or code.
It lives only in the environment variable. If you ever need to rotate the
key, simply update the env var — no file changes required.

## Creating & Verifying the Collection

Run the standalone setup + verification script:

```bash
# Create (or verify) the default collection 'filmer_subtitles'
python scripts/setup_qdrant_collection.py

# Use a custom collection name
python scripts/setup_qdrant_collection.py --collection filmer_subtitles

# Dry-run: connect + check existence, print what WOULD be done, no writes
python scripts/setup_qdrant_collection.py --dry-run

# Keep the test point after verification (for debugging)
python scripts/setup_qdrant_collection.py --keep-test-point

# Use a non-default config file
python scripts/setup_qdrant_collection.py --config /path/to/qdrant.json
```

### What the script does

1. Reads `config/qdrant.json` for `url`, `embedding_dim`, `collection_prefix`.
2. Reads the API key from the `QDRANT_API_KEY` env var (exits with a clear
   error if the env var is missing).
3. Connects via `qdrant_client` (prints `pip install qdrant-client` if missing).
4. Checks if the collection exists; creates it if not (384-dim, Cosine distance).
5. **Real verification**: upserts one deterministic 384-dim test point,
   queries it back, confirms the round-trip, then deletes the test point.
6. Prints a masked summary (URL, collection name, point count, status).

### CLI options

| Flag | Default | Description |
|---|---|---|
| `--collection` | `filmer_subtitles` | Collection name |
| `--config` | `config/qdrant.json` | Path to the Qdrant config JSON |
| `--dry-run` | *(off)* | Connect + check existence only; no writes |
| `--keep-test-point` | *(off)* | Do not delete the test point after verification |

## Collection Naming Convention

The default collection name is `filmer_subtitles` (prefix `filmer` +
`_subtitles`). You can override it with `--collection`:

```bash
python scripts/setup_qdrant_collection.py --collection filmer_narration
```

## How the Pipeline Uses It

The pipeline scripts (`scripts/run_pipeline.py`, `scripts/run_test_scenario.py`,
`scripts/run_stage.py`) accept a `--vector-db qdrant` flag to use Qdrant as the
vector backend:

```bash
# Index + search against Qdrant
python scripts/run_pipeline.py --vector-db qdrant --qdrant-url http://172.20.1.53:6333

# Or let the env var provide the URL
export QDRANT_URL="http://172.20.1.53:6333"
python scripts/run_pipeline.py --vector-db qdrant
```

The `--qdrant-url` flag and `QDRANT_URL` env var override the `url` field in
`config/qdrant.json`. The `--qdrant-api-key` flag and `QDRANT_API_KEY` env var
provide the API key (the env var is the recommended path).

The `create_vector_db` factory in [`src/core/vector_db.py`](src/core/vector_db.py)
selects the backend, and [`src/adapters/qdrant_adapter.py`](src/adapters/qdrant_adapter.py)
performs the actual operations with lazy `qdrant_client` import and
key-safe error messages.

## Security Notes

- **The API key is never hardcoded** in any file, script, or config.
- The key is only read from the `QDRANT_API_KEY` environment variable.
- `config/qdrant.json` references the key by env var name (`api_key_env`),
  not by value.
- Error messages from the Qdrant adapter mask the key (first 3 + last 4 chars).
- The E2E runbook (`scripts/server_runbook_e2e.sh`) prints only
  "set"/"not set" for the key, never the value.
