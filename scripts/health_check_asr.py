#!/usr/bin/env python
"""Health-check + real transcription test for the LiteLLM ASR gateway.

Step A — per-service health:
    For every enabled service, calls ``ASRAdapter.health_check`` (GET /models)
    and prints a GREEN / RED line, e.g.:

        🟢 GREEN  OK    asr-ismc           reachable=True auth_ok=True models_found=12
        🔴 RED    FAIL  whisper-persian-4  unreachable (connection error)

Step B — real transcription test (failover):
    If a test audio is provided via ``--audio`` (or a 5s tone can be generated
    with ffmpeg when ffmpeg is on PATH), runs ``transcribe_to_srt`` and:
      * prints which service actually served it (failover path),
      * prints the first 3 lines of the produced SRT + entry count + language,
      * re-parses the SRT to verify it is non-empty and parseable,
      * prints 🟢 SRT OK / 🔴 SRT FAIL.

Summary table + exit code:
    Exit 0 if the **primary** (first enabled) service is GREEN, else 1.

Usage (on the server):
    python scripts/health_check_asr.py
    python scripts/health_check_asr.py --audio /path/to/some.wav
    python scripts/health_check_asr.py --base-url https://ai.ismc.ir/api/v1
    python scripts/health_check_asr.py --language fa

Security: the API key is read from ``LITELLM_API_KEY`` (or ``--api-key``);
it is never written to disk.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.adapters.asr_adapter import (  # noqa: E402
    ASRAdapter,
    ASRConfigError,
    ASRError,
    load_asr_config,
)
from src.utils.srt_parser import parse_srt_file  # noqa: E402

LINE = "=" * 70


def _resolve_config_path(raw: str) -> Path:
    p = Path(raw)
    if p.exists():
        return p
    candidate = Path(__file__).resolve().parent.parent / raw
    if candidate.exists():
        return candidate
    return p


def _maybe_apply_overrides(services, api_key: str, base_url: str):
    """Return (services, key_env_note). Overrides base_url on a copy of each
    service; the API key is handled by setting the env var once below."""
    if base_url:
        for s in services:
            s.base_url = base_url
    return services


def _ensure_api_key(services, api_key_override: str) -> bool:
    """Make the API key available to the adapter (env-based). Returns True if
    at least one service will find a key."""
    if api_key_override:
        for s in services:
            os.environ[s.api_key_env] = api_key_override
        return True
    return any(os.environ.get(s.api_key_env, "").strip() for s in services)


def _generate_sample_audio(out_path: Path) -> bool:
    """Generate a ~5s 440Hz tone via ffmpeg if available. Never raises."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    try:
        cmd = [ffmpeg, "-y", "-f", "lavfi",
               "-i", "sine=frequency=440:duration=5", str(out_path)]
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        return out_path.exists() and out_path.stat().st_size > 0
    except Exception as e:
        print(f"   (ffmpeg sample generation failed: {e})")
        return False


def step_a_health(adapter: ASRAdapter, services) -> tuple:
    """Run per-service health checks. Returns (results, primary_green)."""
    print()
    print(LINE)
    print("Step A — per-service health (GET /models)")
    print(LINE)
    results = []
    for svc in services:
        if not svc.enabled:
            print(f"⚪  SKIP   {svc.name:<20} (disabled)")
            continue
        r = adapter.health_check(svc)
        results.append((svc, r))
        if r["status"] == "green":
            print(f"🟢 GREEN  OK    {svc.name:<20} "
                  f"reachable={r['reachable']} auth_ok={r['auth_ok']} "
                  f"models_found={r['models_found']}")
        else:
            # Detail already explains auth vs unreachable.
            tag = "unreachable" if not r["reachable"] else "degraded"
            print(f"🔴 RED    FAIL  {svc.name:<20} {tag}: {r['detail']}")
    primary_green = bool(results) and results[0][1]["status"] == "green"
    return results, primary_green


def step_b_real_test(adapter: ASRAdapter, audio: Path, language: str) -> bool:
    """Run a real transcription with failover; verify the SRT. Returns True
    if the SRT was produced and parsed successfully."""
    print()
    print(LINE)
    print("Step B — real transcription test (with failover)")
    print(LINE)

    tmp_srt = Path(tempfile.mkdtemp(prefix="asr_health_")) / "test.srt"
    try:
        out = adapter.transcribe_to_srt(audio, tmp_srt, language=language)
    except ASRError as e:
        print(f"🔴 TRANSCRIBE FAIL: {e}")
        for name, err in (e.errors or {}).items():
            print(f"     - {name}: {err}")
        return False
    except Exception as e:
        print(f"🔴 TRANSCRIBE FAIL (unexpected): {e}")
        return False

    print(f"   Served by service : {out.get('service')}")
    print(f"   Entries           : {out.get('entries')}")
    print(f"   Language          : {out.get('language') or '(not reported)'}")
    print(f"   SRT path          : {out['srt_path']}")

    # First 3 lines of the SRT.
    lines = Path(out["srt_path"]).read_text(encoding="utf-8").splitlines()
    print("   First 3 lines     :")
    for ln in lines[:3]:
        print(f"     | {ln}")

    # Verify parseable + non-empty.
    try:
        parsed = parse_srt_file(Path(out["srt_path"]))
    except Exception as e:
        print(f"🔴 SRT FAIL: could not re-parse: {e}")
        return False
    if not parsed:
        print("🔴 SRT FAIL: parsed 0 entries")
        return False
    print(f"🟢 SRT OK: re-parsed {len(parsed)} entries")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Health-check + real transcription test for ASR.")
    parser.add_argument("--config", default="config/asr.json",
                        help="ASR config JSON (default: config/asr.json)")
    parser.add_argument("--api-key", default=None,
                        help="Override API key (else env LITELLM_API_KEY)")
    parser.add_argument("--base-url", default=None,
                        help="Override base URL for all services")
    parser.add_argument("--audio", default=None,
                        help="Path to a test audio file (else try ffmpeg tone)")
    parser.add_argument("--language", default="fa",
                        help="Language for the real test (default: fa, 'auto' ok)")
    args = parser.parse_args()

    config_path = _resolve_config_path(args.config)
    print(LINE)
    print("ASR health check — LiteLLM AI Gateway")
    print(LINE)

    try:
        services = load_asr_config(config_path)
    except ASRConfigError as e:
        print(f"\n❌ Config error: {e}", file=sys.stderr)
        return 1

    services = _maybe_apply_overrides(services, args.api_key, args.base_url)
    enabled = [s for s in services if s.enabled]
    if not enabled:
        print("\n❌ No enabled services.", file=sys.stderr)
        return 1

    if not _ensure_api_key(enabled, args.api_key):
        print("\n⚠️  No API key found (env LITELLM_API_KEY not set, no "
              "--api-key). Health checks will report auth failures.")

    adapter = ASRAdapter(services)

    # ── Step A ──
    results, primary_green = step_a_health(adapter, enabled)

    # ── Step B ──
    srt_ok = False
    audio = Path(args.audio) if args.audio else None
    if audio is not None and audio.exists():
        srt_ok = step_b_real_test(adapter, audio, args.language)
    else:
        if args.audio:
            print(f"\n⚠️  --audio path does not exist: {args.audio}")
            print("   Skipping real transcription test (Step B).")
        else:
            # Try to generate a sample tone inside a temp dir (cleaned up
            # when the block exits; the test runs while it still exists).
            with tempfile.TemporaryDirectory(prefix="asr_tone_") as td:
                sample = Path(td) / "sample.wav"
                if _generate_sample_audio(sample):
                    print(f"\n   (generated sample tone: {sample})")
                    srt_ok = step_b_real_test(adapter, sample, args.language)
                else:
                    print("\n⚠️  No --audio provided and ffmpeg not available, so a")
                    print("   sample tone could not be generated. Skipping Step B.")
                    print("   To run the real test, pass: --audio /path/to/some.wav")

    # ── Summary ──
    print()
    print(LINE)
    print("Summary")
    print(LINE)
    print(f"{'service':<22}{'status':<10}detail")
    for svc, r in results:
        status = "GREEN" if r["status"] == "green" else "RED"
        print(f"{svc.name:<22}{status:<10}{r['detail']}")
    if results:
        verdict = "PASS (primary GREEN)" if primary_green else "FAIL (primary RED)"
    else:
        verdict = "FAIL (no services checked)"
    print(f"\nOverall: {verdict}")

    return 0 if primary_green else 1


if __name__ == "__main__":
    sys.exit(main())
