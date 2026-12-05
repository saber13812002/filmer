# ASR Service (LiteLLM AI Gateway) — Multi-config, Failover Speech-to-Text

This module adds a **remote, multi-config, failover-capable** speech-to-text
(ASR) backend to the `filmer` pipeline. The backend is the **LiteLLM AI
Gateway**, an OpenAI-compatible service exposing the `audio/transcriptions`
endpoint. It is used *in addition to* (not instead of) the existing local
`faster-whisper` path.

> **IMPORTANT — nothing was executed from the development environment.**
> The agent that wrote this code could **not** run any command (no shell, no
> network, no `curl`/`requests`/`python`). **All live results — the actual
> model list, the GREEN/RED health status, and any real `.srt` output — come
> from you running the scripts on the server** (the machine that has network
> access to the LiteLLM gateway *and* the API key). Everything below is
> static, reviewed-by-reading code and the commands you run.

---

## 1. The two endpoints (same service)

| Endpoint | URL | Notes |
|---|---|---|
| **Internal** (IP, faster) | `http://172.30.0.133:4000/v1` | Plain HTTP, direct IP. Lowest latency; use from inside the network. **Default in `config/asr.json`.** |
| **Public** (DNS, TLS) | `https://ai.ismc.ir/api/v1` | DNS + TLS. Use from outside the network or when the IP is unreachable. |

Both are the *same* gateway. The base URL **must include the trailing `/v1`**
segment (the adapter appends `/audio/transcriptions` or `/models` to it).
Do **not** use `https://ai.ismc.ir/api` without the trailing slash — it 308-redirects to `/api/`.

- **Transcription:** `POST {base_url}/audio/transcriptions`
- **Models:** `GET {base_url}/models`
- **Auth:** `Authorization: Bearer <LITELLM_API_KEY>` on both.

### Request format (transcription)
Multipart form-data:
- `file` (required) — the audio file (e.g. `.wav`).
- `model` (required) — e.g. `asr-ismc`.
- `language` (optional) — e.g. `fa`, `en`; omit to auto-detect.

### Response format (the important difference from standard Whisper)
```json
{
  "text": "full transcribed text",
  "language": "fa",
  "duration": 12.3,
  "segments": [
    { "start": "0:00:3.480", "end": "0:00:7.120", "text": "..." },
    { "start": "0:00:7.120", "end": "0:01:1.000", "text": "..." }
  ]
}
```
- `segments[].start` / `.end` are **strings in `H:MM:S.mmm` format** (e.g.
  `"0:00:3.480"`), **not** `HH:MM:SS,mmm` and **not** epoch seconds.
- `segments` **may be empty, missing, or `null`** — the module handles that
  (see §7). Sub-fields like `words` / `usage` may be `null` and are ignored.

---

## 2. Set the API key (never hardcode it)

The key is **never** written to any file. Each service reads it from the
environment variable named by its `api_key_env` field (default
`LITELLM_API_KEY`).

```bat
:: Windows cmd.exe
set LITELLM_API_KEY=your-key-here
```
```sh
# Linux / macOS
export LITELLM_API_KEY=your-key-here
```

You can also pass it per-run with `--api-key` to the scripts (still not
persisted), or point a service at a different env var via its `api_key_env`.

---

## 3. Discover the models (find the exact "Whisper Persian 4" id)

Run on the server:

```bat
set LITELLM_API_KEY=your-key-here
python scripts\discover_asr_models.py
```

What to look for:
- A `🟢 [PASS]` line per reachable service, followed by the **full model list**
  (id + mode) and a filtered **ASR-relevant** list.
- Any model whose id looks like **Whisper Persian 4** (contains `whisper` +
  `fa`/`persian`/`4`/`v4`) is highlighted:
  `⭐ CANDIDATE for backup (Whisper Persian 4): <id>`.

**Action:** copy that exact `<id>` into `config/asr.json` → the backup
service's `"model"` field (replacing the placeholder `"whisper-persian-4"`).
The primary `asr-ismc` model is already confirmed working; only the backup
id needs to be pinned after discovery.

Useful flags:
```bat
python scripts\discover_asr_models.py --base-url https://ai.ismc.ir/api/v1
python scripts\discover_asr_models.py --config config\asr.json
python scripts\discover_asr_models.py --api-key your-key-here
```
Exit code `0` if at least one service is reachable, else `1`.

---

## 4. Health check + real transcription test

Run on the server:

```bat
set LITELLM_API_KEY=your-key-here
python scripts\health_check_asr.py
```

**Step A — per-service health** prints one line per enabled service:
```
🟢 GREEN  OK    asr-ismc           reachable=True auth_ok=True models_found=12
🔴 RED    FAIL  whisper-persian-4  unreachable: ConnectionError
```
- **GREEN / OK** = `GET /models` returned 200 (reachable *and* auth ok).
- **RED / FAIL** = either unreachable (connection error) or auth failed (401).
  The `detail` column says which.

**Step B — real transcription test** (with failover): if you pass `--audio`
(or ffmpeg is on PATH so a 5s test tone can be generated), it runs
`transcribe_to_srt`, then prints which service actually served it (the
failover path), the first 3 lines of the produced SRT, the entry count, and
the detected language, and re-parses the SRT to verify it:
```
   Served by service : asr-ismc
   Entries           : 4
   Language          : fa
🟢 SRT OK: re-parsed 4 entries
```
If no audio and no ffmpeg, Step B is skipped cleanly (Step A still runs).

Flags:
```bat
python scripts\health_check_asr.py --audio C:\path\to\sample.wav
python scripts\health_check_asr.py --base-url https://ai.ismc.ir/api/v1
python scripts\health_check_asr.py --language auto
```
**Summary table** (service / status / detail) is printed last. Exit code `0`
if the **primary** service is GREEN, else `1`.

---

## 5. Configure primary / backup / alternatives

The single source of truth is **`config/asr.json`** — an **ordered** list of
services. **Index 0 = primary**; later entries are fallbacks. Each entry:

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | Human-readable service label (e.g. `asr-ismc`). |
| `base_url` | yes | Gateway base URL **including** `/v1`. |
| `model` | yes | Model id sent in the request. For the backup this is a **placeholder** until you pin it via discovery. |
| `api_key_env` | no (default `LITELLM_API_KEY`) | Env var name holding the key (never the key itself). |
| `default_language` | no (default `fa`) | Default language. |
| `timeout` | no (default `120.0`) | HTTP timeout (seconds). |
| `enabled` | no (default `true`) | Include in failover. Set `false` to skip a service. |
| `note` | no | Free-form operator note (ignored by code). |

To add another fallback, append another object to the `services` array (order
= failover order). To disable one, set `"enabled": false`. The config file
also accepts extra fields (e.g. the `_comment` key) without failing.

The adapter's `load_asr_config(path)` reads this file into validated
`ASRServiceConfig` Pydantic models (order preserved).

---

## 6. Using the ASR backend in the pipeline

`TranscribeStage` now has two backends (backward-compatible — the local
`faster-whisper` path is unchanged and remains the default):

- `backend="local"` (default) — faster-whisper, as before.
- `backend="asr"` — the LiteLLM gateway via `ASRAdapter.transcribe_to_srt`,
  with **automatic fallback to local faster-whisper** if the gateway fails.

The CLI exposes `--asr-config` (optional). When present, the `transcribe`
stage routes through the ASR backend; when absent, behavior is unchanged.

```bat
:: Single stage via the remote ASR gateway
python scripts\run_stage.py transcribe --project-id tt0133093 --asr-config config\asr.json --transcribe-language fa

:: Full pipeline with the transcribe stage on the ASR backend
python scripts\run_pipeline.py --project-id tt0133093 --stages transcribe ingest --asr-config config\asr.json
```

The output JSON (`transcribe_output.json`) records `"backend": "asr"` and the
`"asr_service"` name that served the request.

---

## 7. The SRT guarantee (segment fallback)

`_result_to_srt_entries()` **always** produces a valid, non-empty `.srt`:

1. **If `segments` is a non-empty list** → one SRT entry per segment. Each
   segment's `start`/`end` (the `H:MM:S.mmm` strings) are parsed to seconds by
   `_hms_to_seconds()` (handles 1- or 2-digit hours, `:` separators, and
   `.mmm` / `,mmm` fractions) and converted to standard `HH:MM:SS,mmm`
   timestamps by the existing `srt_timestamp()` / `write_srt()` in
   `src/utils/srt_writer.py` (reused, not duplicated).
2. **If `segments` is empty, missing, or `null`** → a **single entry spanning
   `0 → duration`** (using `result["duration"]`, or a 1s estimate if absent)
   holding the full `text`.

So a valid SRT is written in both cases — you never get an empty or broken
file from a gateway that omits segments.

---

## 8. Administration integration (future UI)

`config/asr.json` is the **single source of truth** for the ASR backend. A
future admin UI can simply **read/write this JSON file** to:
- change the failover order (reorder the array),
- enable/disable a service (`enabled`),
- change `default_language` or `timeout`,
- pin the discovered backup `model` id.

No code changes are required — `load_asr_config()` re-validates on every run,
so the UI only needs to keep the JSON schema valid.

---

## 9. Files added / changed

| File | Task |
|---|---|
| `src/adapters/asr_adapter.py` | 1 — `ASRServiceConfig`, `ASRAdapter` (failover `transcribe`, `transcribe_to_srt`, `_result_to_srt_entries`, `_hms_to_seconds`, `health_check`, `discover_models`, `list_asr_models`), `load_asr_config`. |
| `config/asr.json` | 2 — ordered primary/backup config. |
| `scripts/discover_asr_models.py` | 3 — model discovery + Whisper Persian 4 candidate highlight. |
| `scripts/health_check_asr.py` | 4 — per-service GREEN/RED + real transcription test. |
| `src/stages/transcribe.py` | 5 — optional `backend`/`asr_config_path` (non-breaking). |
| `scripts/run_stage.py`, `scripts/run_pipeline.py` | 5 — optional `--asr-config`. |
| `requirements.txt` | 5 — added `requests`. |
| `ASR_SERVICE.md` | 6 — this document. |
