"""ASR (speech-to-text) adapter for the LiteLLM AI Gateway.

The ASR backend is an OpenAI-compatible gateway (LiteLLM) exposing the
``audio/transcriptions`` endpoint. Two endpoints of the *same* service are
known:

  - Public (DNS, TLS):      ``https://ai.ismc.ir/api/v1``
  - Internal (IP, faster):  ``http://172.30.0.133:4000/v1``

Key differences from standard Whisper/OpenAI SRT:

  * Request is **multipart form-data** (``file``, ``model``, optional ``language``).
  * Segment ``start``/``end`` values are **strings in ``H:MM:S.mmm`` format**
    (e.g. ``"0:00:3.480"``) — *not* ``HH:MM:SS,mmm`` and *not* epoch seconds.
  * ``segments`` may be empty / missing / null, in which case this module
    falls back to a **single SRT entry spanning ``0 -> duration``** so a valid
    ``.srt`` is always produced.

Security:
  The API key is **never** hardcoded. It is read from the environment variable
  named by ``ASRServiceConfig.api_key_env`` (default: ``LITELLM_API_KEY``).

Failover:
  ``ASRAdapter`` holds an *ordered* list of services (index 0 = primary).
  ``transcribe()`` tries each enabled service in order and fails over to the
  next one on any error. If all services fail, an ``ASRError`` summarizing
  every failure is raised.
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Union

import requests
from pydantic import BaseModel, Field

from src.utils.srt_parser import SRTEntry
from src.utils.srt_writer import write_srt

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Errors
# ──────────────────────────────────────────────────────────────────────────────

class ASRError(Exception):
    """Raised when transcription fails across **all** configured services.

    The message summarizes each service's individual error so operators can
    see why failover did not succeed.
    """
    def __init__(self, message: str, errors: Optional[Dict[str, str]] = None):
        super().__init__(message)
        self.errors = errors or {}


class ASRConfigError(Exception):
    """Raised when the ASR config file cannot be loaded or is invalid."""


# ──────────────────────────────────────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────────────────────────────────────

class ASRServiceConfig(BaseModel):
    """Configuration for a single ASR service endpoint.

    A list of these (ordered) forms the failover chain. Index 0 is the
    primary; subsequent entries are fallbacks.
    """
    name: str = Field(..., description="Human-readable service name (e.g. 'asr-ismc')")
    base_url: str = Field(
        ...,
        description="Gateway base URL including the versioned path, "
                    "e.g. 'http://172.30.0.133:4000/v1' or 'https://ai.ismc.ir/api/v1'. "
                    "Must already include the trailing '/v1' segment.",
    )
    model: str = Field(
        ...,
        description="Model id sent in the transcriptions request "
                    "(e.g. 'asr-ismc'). For the backup service this is a "
                    "placeholder until confirmed via discover_asr_models.py.",
    )
    api_key_env: str = Field(
        default="LITELLM_API_KEY",
        description="Name of the environment variable holding the API key. "
                    "The key itself is NEVER stored in the config.",
    )
    default_language: str = Field(default="fa", description="Default language code")
    timeout: float = Field(default=120.0, gt=0, description="HTTP timeout in seconds")
    enabled: bool = Field(default=True, description="Include this service in failover")
    note: Optional[str] = Field(
        default=None,
        description="Free-form note (e.g. 'Set exact model id after discovery'). "
                    "Ignored by the adapter, useful for operators.",
    )

    class Config:
        extra = "allow"  # tolerate operator-added comment-ish fields in JSON


# ──────────────────────────────────────────────────────────────────────────────
# Time parsing helpers
# ──────────────────────────────────────────────────────────────────────────────

# Matches H:MM:S.mmm / HH:MM:S.mmm / H:MM:S,mmm etc.
#  - 1-2 digit hours, 2-digit minutes, 1-2 digit seconds,
#  - '.' or ',' fractional part of 1-3 digits.
_HMS_RE = re.compile(
    r"^\s*(\d{1,2})"      # hours
    r"[:.]"
    r"(\d{1,2})"          # minutes
    r"[:.]"
    r"(\d{1,2})"          # seconds
    r"(?:[.,](\d{1,3}))?" # optional fraction
    r"\s*$"
)


def _hms_to_seconds(s: Union[str, int, float]) -> float:
    """Parse ``H:MM:S.mmm`` (or a plain number) into seconds.

    Handles the gateway's segment-time format, e.g. ``"0:00:3.480"`` → ``3.48``.
    Accepts 1- or 2-digit hours, ``:`` separators, and ``.mmm``/`,mmm``
    fractions. Also accepts plain numeric values (float/int/numeric-string) as
    a defensive fallback.

    Raises:
        ValueError: If the string cannot be parsed.
    """
    if s is None:
        raise ValueError("Cannot parse None as a time value")

    # Plain number (defensive: some responses might send floats)
    if isinstance(s, (int, float)):
        return float(s)

    if not isinstance(s, str):
        raise ValueError(f"Unsupported time value type: {type(s)!r}")

    text = s.strip()
    if not text:
        raise ValueError("Empty time string")

    # Fast path: plain number string, e.g. "3.5"
    try:
        return float(text)
    except ValueError:
        pass

    m = _HMS_RE.match(text)
    if not m:
        raise ValueError(f"Cannot parse time string: {s!r}")

    hours, minutes, seconds, frac = m.groups()
    total = int(hours) * 3600 + int(minutes) * 60 + int(seconds)
    if frac is not None:
        # Normalize the fraction as the leading digits of the decimal part
        # (pad right): "480" -> 0.480, "48" -> 0.48, "4" -> 0.4.
        frac = (frac + "000")[:3]
        total += int(frac) / 1000.0
    return total


# ──────────────────────────────────────────────────────────────────────────────
# Adapter
# ──────────────────────────────────────────────────────────────────────────────

# Heuristic match for "ASR-ish" models during discovery.
_ASR_NAME_RE = re.compile(r"asr|ismc|whisper|persian|\bfa\b", re.IGNORECASE)

# Stronger heuristic for the "Whisper Persian 4" backup candidate.
_WHISPER_FA4_RE = re.compile(
    r"whisper.*(\bfa\b|persian|4|v4)|(\bfa\b|persian).*whisper",
    re.IGNORECASE,
)


class ASRAdapter:
    """Multi-service ASR client with failover for the LiteLLM gateway."""

    def __init__(self, services: List[ASRServiceConfig]):
        """Initialize the adapter with an ordered list of services.

        Args:
            services: Failover-ordered list. Index 0 = primary.
        """
        if not services:
            raise ValueError("ASRAdapter requires at least one service")
        self.services = list(services)

    # ── Key handling ───────────────────────────────────────────────────────

    def _get_api_key(self, svc: ASRServiceConfig) -> str:
        """Read the API key from the environment.

        Args:
            svc: The service whose ``api_key_env`` names the env var.

        Returns:
            The API key string.

        Raises:
            ASRError: If the env var is missing or empty.
        """
        key = os.environ.get(svc.api_key_env, "").strip()
        if not key:
            raise ASRError(
                f"API key not found: environment variable '{svc.api_key_env}' "
                f"is not set (needed by ASR service '{svc.name}'). "
                f"Export it before running, e.g. on Windows cmd.exe: "
                f"`set {svc.api_key_env}=your-key`."
            )
        return key

    # ── Discovery ──────────────────────────────────────────────────────────

    def discover_models(self, svc: ASRServiceConfig) -> List[dict]:
        """Query ``GET {base_url}/models`` and return the parsed model list.

        On network/auth errors this does **not** raise; it logs and returns
        ``[]`` so callers (e.g. ``health_check``) can distinguish failure.
        """
        url = f"{svc.base_url.rstrip('/')}/models"
        try:
            key = self._get_api_key(svc)
        except ASRError as e:
            logger.error("discover_models(%s): %s", svc.name, e)
            return []
        try:
            resp = requests.get(url, headers={"Authorization": f"Bearer {key}"},
                                timeout=svc.timeout)
            if resp.status_code != 200:
                logger.warning(
                    "discover_models(%s): HTTP %s from %s",
                    svc.name, resp.status_code, url,
                )
                return []
            data = resp.json()
            models = data.get("data") if isinstance(data, dict) else data
            if not isinstance(models, list):
                logger.warning(
                    "discover_models(%s): unexpected response shape from %s",
                    svc.name, url,
                )
                return []
            return models
        except requests.exceptions.RequestException as e:
            logger.error("discover_models(%s): network error: %s", svc.name, e)
            return []

    def list_asr_models(self) -> List[dict]:
        """Collect ASR-relevant models from every enabled service.

        Returns a flat list of dicts; each entry is annotated with
        ``"service"`` (the ``ASRServiceConfig.name`` it came from).
        """
        results: List[dict] = []
        for svc in self.services:
            if not svc.enabled:
                continue
            for model in self.discover_models(svc):
                if not isinstance(model, dict):
                    continue
                if self._is_asr_model(model):
                    entry = dict(model)
                    entry["service"] = svc.name
                    results.append(entry)
        return results

    @staticmethod
    def _is_asr_model(model: dict) -> bool:
        """True if the model looks like an ASR/transcription model."""
        mode = str(model.get("mode") or "").lower()
        if mode == "transcription":
            return True
        model_id = str(model.get("id") or model.get("name") or "")
        return bool(_ASR_NAME_RE.search(model_id))

    # ── Transcription (with failover) ──────────────────────────────────────

    def transcribe(self, audio_path: Path, language: str = "auto") -> dict:
        """Transcribe ``audio_path``, failing over services in order.

        Args:
            audio_path: Path to the audio file to transcribe.
            language: Language code (e.g. ``"fa"``) or ``"auto"`` to let the
                gateway auto-detect.

        Returns:
            Dict with keys: ``text``, ``language``, ``duration``, ``segments``,
            ``service`` (name of the service that succeeded).

        Raises:
            ASRError: If every enabled service fails.
        """
        audio_path = Path(audio_path)
        if not audio_path.exists():
            raise ASRError(f"Audio file not found: {audio_path}")

        errors: Dict[str, str] = {}
        tried = 0
        for svc in self.services:
            if not svc.enabled:
                continue
            tried += 1
            try:
                result = self._transcribe_with_service(svc, audio_path, language)
                result["service"] = svc.name
                return result
            except Exception as e:  # noqa: BLE001 — deliberate: fail over on any error
                logger.warning(
                    "transcribe: service '%s' failed: %s", svc.name, e
                )
                errors[svc.name] = str(e)

        if tried == 0:
            raise ASRError("No enabled ASR services configured")

        summary = "; ".join(f"{name}: {err}" for name, err in errors.items())
        raise ASRError(
            f"All {tried} ASR service(s) failed. Details -> {summary}",
            errors=errors,
        )

    def _transcribe_with_service(
        self, svc: ASRServiceConfig, audio_path: Path, language: str
    ) -> dict:
        """POST a single multipart transcription request to one service."""
        url = f"{svc.base_url.rstrip('/')}/audio/transcriptions"
        key = self._get_api_key(svc)

        data: Dict[str, str] = {"model": svc.model}
        if language and language != "auto":
            data["language"] = language

        with open(audio_path, "rb") as f:
            files = {"file": (audio_path.name, f, "audio/wav")}
            resp = requests.post(
                url,
                headers={"Authorization": f"Bearer {key}"},
                data=data,
                files=files,
                timeout=svc.timeout,
            )

        if resp.status_code < 200 or resp.status_code >= 300:
            raise ASRError(
                f"HTTP {resp.status_code} from {svc.name} ({url}): "
                f"{resp.text[:300]}"
            )

        body = resp.json()
        if not isinstance(body, dict):
            raise ASRError(f"Unexpected (non-object) response from {svc.name}")

        return {
            "text": body.get("text") or "",
            "language": body.get("language") or "",
            "duration": body.get("duration"),
            "segments": body.get("segments") or [],
        }

    # ── SRT conversion ─────────────────────────────────────────────────────

    def _result_to_srt_entries(self, result: dict) -> List[SRTEntry]:
        """Convert a transcription result into ``SRTEntry`` objects.

        Guarantees a non-empty list: if ``segments`` is present and usable,
        one entry per segment; otherwise a **single entry spanning
        ``0 -> duration``** (or a 1s estimate if duration is missing) holding
        the full ``text``.
        """
        text = (result.get("text") or "").strip()
        segments = result.get("segments") or []
        duration = result.get("duration")

        entries: List[SRTEntry] = []

        # Try per-segment entries. (Non-list segments — e.g. a dict if the
        # gateway ever deviates — fall through to the single-entry fallback
        # below, which preserves the full `text`.)
        if segments and not isinstance(segments, (list, tuple)):
            logger.warning(
                "Unexpected 'segments' type %s; falling back to single entry.",
                type(segments).__name__,
            )
            segments = None
        if isinstance(segments, (list, tuple)) and len(segments) > 0:
            for seg in segments:
                if not isinstance(seg, dict):
                    continue
                seg_text = (seg.get("text") or "").strip()
                try:
                    start = _hms_to_seconds(seg.get("start"))
                    end = _hms_to_seconds(seg.get("end"))
                except (ValueError, TypeError):
                    logger.warning(
                        "Skipping segment with unparseable times: %r", seg,
                    )
                    continue
                if not seg_text:
                    continue
                if end <= start:
                    # Guard against zero/negative-duration entries.
                    end = start + 0.5
                entries.append(SRTEntry(
                    index=len(entries) + 1,
                    start_time=start,
                    end_time=end,
                    text=seg_text,
                ))

        # Fallback: no usable segments → single entry 0 -> duration.
        if not entries:
            try:
                dur = float(duration) if duration is not None else 1.0
            except (TypeError, ValueError):
                dur = 1.0
            if dur <= 0:
                dur = 1.0
            entries.append(SRTEntry(
                index=1,
                start_time=0.0,
                end_time=dur,
                text=text if text else "(no transcription)",
            ))

        return entries

    def transcribe_to_srt(
        self,
        audio_path: Path,
        output_path: Path,
        language: str = "auto",
    ) -> dict:
        """Transcribe and write an ``.srt`` file.

        Args:
            audio_path: Input audio file.
            output_path: Destination ``.srt`` path (parent dirs created).
            language: Language code or ``"auto"``.

        Returns:
            ``{"srt_path": str, "entries": int, "service": str, "language": str}``
        """
        output_path = Path(output_path)
        result = self.transcribe(audio_path, language=language)
        entries = self._result_to_srt_entries(result)
        write_srt(entries, output_path)
        return {
            "srt_path": str(output_path),
            "entries": len(entries),
            "service": result.get("service"),
            "language": result.get("language") or "",
        }

    # ── Health check ───────────────────────────────────────────────────────

    def health_check(self, svc: ASRServiceConfig) -> dict:
        """Check reachability + auth for a single service via ``GET /models``.

        **Never raises.** Always returns a dict:
            ``{"service", "status" ("green"/"red"), "reachable", "auth_ok",
            "models_found", "detail"}``
        """
        url = f"{svc.base_url.rstrip('/')}/models"
        base = {
            "service": svc.name,
            "status": "red",
            "reachable": False,
            "auth_ok": False,
            "models_found": 0,
            "detail": "",
        }
        try:
            key = self._get_api_key(svc)
        except ASRError as e:
            base["detail"] = f"config error: {e}"
            return base

        try:
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {key}"},
                timeout=svc.timeout,
            )
        except requests.exceptions.RequestException as e:
            base["detail"] = f"unreachable: {e.__class__.__name__}"
            return base

        if resp.status_code == 200:
            try:
                data = resp.json()
                models = data.get("data") if isinstance(data, dict) else data
                count = len(models) if isinstance(models, list) else 0
            except ValueError:
                count = 0
            base.update(
                status="green",
                reachable=True,
                auth_ok=True,
                models_found=count,
                detail="OK",
            )
        elif resp.status_code == 401:
            base.update(
                reachable=True,
                auth_ok=False,
                detail="auth failed (401 Unauthorized)",
            )
        else:
            base.update(
                reachable=True,
                detail=f"HTTP {resp.status_code} from {url}",
            )
        return base


# ──────────────────────────────────────────────────────────────────────────────
# Config loading
# ──────────────────────────────────────────────────────────────────────────────

def load_asr_config(path: Union[str, Path]) -> List[ASRServiceConfig]:
    """Load an ordered list of ``ASRServiceConfig`` from a JSON file.

    The JSON file must contain either:
      * a top-level JSON **array** of service objects, or
      * a top-level **object** with a ``"services"`` array.

    Args:
        path: Path to the config file.

    Returns:
        List of validated ``ASRServiceConfig`` models (order preserved).

    Raises:
        ASRConfigError: If the file is missing, malformed, or invalid.
    """
    path = Path(path)
    if not path.exists():
        raise ASRConfigError(f"ASR config file not found: {path}")

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        raise ASRConfigError(f"Failed to read ASR config {path}: {e}") from e

    if isinstance(raw, dict):
        raw = raw.get("services")
    if not isinstance(raw, list):
        raise ASRConfigError(
            f"ASR config {path} must contain a JSON array of services "
            f"(or an object with a 'services' array)."
        )
    if not raw:
        raise ASRConfigError(f"ASR config {path} contains no services")

    try:
        return [ASRServiceConfig(**item) for item in raw]
    except Exception as e:  # pydantic ValidationError etc.
        raise ASRConfigError(f"Invalid ASR service entry in {path}: {e}") from e
