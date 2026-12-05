"""Stage: Transcription — faster-whisper (local) OR LiteLLM ASR gateway.

This stage supports **two backends**, selected by the ``backend`` argument
(or the ``"backend"`` key in the stage config):

  * ``"local"`` (default) — local faster-whisper model (original behavior,
    unchanged).
  * ``"asr"`` — the remote LiteLLM AI Gateway via
    :class:`src.adapters.asr_adapter.ASRAdapter` (multi-service, failover).
    The gateway config is read from ``asr_config_path`` (default
    ``config/asr.json`` relative to the repo root).

The faster-whisper path is fully preserved and remains the default, so this
is a non-breaking change. When ``backend="asr"``, the stage calls
``ASRAdapter.transcribe_to_srt`` and falls back to local faster-whisper if
the gateway fails (so the pipeline is resilient).
"""

import logging
from pathlib import Path
from typing import Any, Dict, Optional, List
import json

from src.stages.base import BaseStage, StageExecutionError
from src.utils.srt_parser import SRTEntry
from src.utils.srt_writer import write_srt


logger = logging.getLogger(__name__)

_AUDIO_EXTS = (".m4a", ".mp3", ".wav", ".flac", ".ogg")


def _cuda_available() -> bool:
    """Return True if a CUDA-capable build of torch is available.

    Never raises: if torch is not installed (or is a CPU build), this
    safely returns False so callers can fall back to CPU.
    """
    try:
        import torch
        return torch.is_available() and torch.cuda.is_available()
    except Exception:
        return False


def _resolve_whisper_device(device: Optional[str]):
    """Resolve the requested device to a (device, compute_type) tuple.

    - None / 'auto'  -> cuda+float16 when available, else cpu+int8
    - 'cuda'         -> cuda+float16 if available, else warn and cpu+int8
    - 'cpu'          -> cpu+int8
    """
    if device is None or device == "auto":
        if _cuda_available():
            return "cuda", "float16"
        return "cpu", "int8"
    if device == "cuda":
        if _cuda_available():
            return "cuda", "float16"
        logger.warning(
            "CUDA was requested for transcription but is not available. "
            "Falling back to CPU (int8)."
        )
        return "cpu", "int8"
    if device == "cpu":
        return "cpu", "int8"
    logger.warning("Unknown device %r for transcription. Falling back to CPU.", device)
    return "cpu", "int8"


def _repo_root() -> Path:
    """Best-effort repo root (two levels above this file's package)."""
    return Path(__file__).resolve().parent.parent.parent


def _default_asr_config_path() -> Path:
    """Default ASR config location: <repo_root>/config/asr.json."""
    return _repo_root() / "config" / "asr.json"


class TranscribeStage(BaseStage):
    """Transcribe a narration audio file to SRT.

    Backend selection:
      * ``backend="local"`` (default) — faster-whisper (unchanged behavior).
      * ``backend="asr"`` — LiteLLM gateway via :class:`ASRAdapter`, with
        automatic fallback to local faster-whisper if the gateway fails.
    """

    def __init__(
        self,
        project_root: Optional[Path] = None,
        model_size: str = "base",
        device: Optional[str] = None,
        compute_type: Optional[str] = None,
        backend: str = "local",
        asr_config_path: Optional[Path] = None,
    ):
        super().__init__(project_root)
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type  # Optional override (float16/int8/float32)
        self.backend = backend  # "local" (default) or "asr"
        self.asr_config_path = Path(asr_config_path) if asr_config_path else None

    # ── BaseStage contract ────────────────────────────────────────────────

    def run(self, project_id: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute transcription stage."""
        config = config or {}

        data_path = self.get_data_path(project_id)
        data_path.mkdir(parents=True, exist_ok=True)

        audio_path = self._find_narration_audio(project_id, config)
        language = self._resolve_language(project_id, config)

        # Allow the stage config to override the backend / ASR config path.
        backend = config.get("backend", self.backend)
        asr_config_path = config.get("asr_config_path") or self.asr_config_path

        if backend == "asr":
            try:
                return self._run_asr(project_id, config, audio_path, language,
                                     asr_config_path, data_path)
            except Exception as e:
                logger.warning(
                    "ASR backend failed (%s); falling back to local faster-whisper.",
                    e,
                )

        # ── Local faster-whisper path (default) ────────────────────────────
        dev, comp = _resolve_whisper_device(self.device)
        if self.compute_type:
            comp = self.compute_type

        model = self._load_model(dev, comp)

        lang_arg = None if language in ("auto", "", None) else language

        segments_iter, info = model.transcribe(
            str(audio_path),
            language=lang_arg,
            vad_filter=True,
        )

        entries: List[SRTEntry] = []
        for seg in segments_iter:
            text = (seg.text or "").strip()
            if not text:
                continue
            entries.append(
                SRTEntry(
                    index=len(entries) + 1,
                    start_time=float(seg.start),
                    end_time=float(seg.end),
                    text=text,
                )
            )

        if not entries:
            raise StageExecutionError(
                "Whisper produced no transcript entries. "
                "The audio may be silent or in an unexpected format."
            )

        srt_path = self.save_output(project_id, self._build_output(
            srt_path=str(data_path / "narration.srt"),
            entries=entries,
            language=language,
            device=dev,
            audio_path=str(audio_path),
            backend="local",
        ))

        return self._build_output(
            srt_path=str(srt_path),
            entries=entries,
            language=language,
            device=dev,
            audio_path=str(audio_path),
            backend="local",
        )

    def _run_asr(self, project_id: str, config: Dict[str, Any],
                 audio_path: Path, language: str,
                 asr_config_path: Optional[Path], data_path: Path) -> Dict[str, Any]:
        """Run the LiteLLM ASR gateway backend (with failover).

        Returns the standard output dict (``backend="asr"``). Raises
        ``StageExecutionError`` if the gateway fails, which ``run`` catches to
        fall back to local faster-whisper.
        """
        from src.adapters.asr_adapter import (
            ASRAdapter,
            ASRError,
            load_asr_config,
        )

        cfg_path = Path(asr_config_path) if asr_config_path else _default_asr_config_path()
        if not cfg_path.exists():
            # Resolve relative to CWD, then repo root, as a convenience.
            for candidate in (cfg_path, _repo_root() / cfg_path):
                if candidate.exists():
                    cfg_path = candidate
                    break
            else:
                raise StageExecutionError(
                    f"ASR backend requested but config not found: {cfg_path}. "
                    f"Pass asr_config_path or create config/asr.json."
                )

        services = load_asr_config(cfg_path)
        adapter = ASRAdapter(services)

        srt_target = data_path / "narration.srt"
        lang_arg = "auto" if language in ("auto", "", None) else language
        try:
            result = adapter.transcribe_to_srt(audio_path, srt_target, language=lang_arg)
        except ASRError as e:
            raise StageExecutionError(
                "ASR gateway transcription failed across all services: "
                f"{e}. Errors: {e.errors}"
            ) from e

        # Re-read entries so save_output's _entries list is populated.
        from src.utils.srt_parser import parse_srt_file
        entries = parse_srt_file(srt_target)
        if not entries:
            raise StageExecutionError(
                "ASR backend produced an empty SRT. The audio may be silent."
            )

        used_service = result.get("service")
        out_lang = result.get("language") or language
        return self._build_output(
            srt_path=str(srt_target),
            entries=entries,
            language=out_lang,
            device="gateway",
            audio_path=str(audio_path),
            backend="asr",
            asr_service=used_service,
            asr_config=str(cfg_path),
        )

    def load_input(self, project_id: str) -> Dict[str, Any]:
        """Collect inputs needed by the transcribe stage.

        Returns a dict with the resolved narration audio path and language.
        Raises StageExecutionError if no audio can be located.
        """
        config = {}
        return {
            "audio_path": self._find_narration_audio(project_id, config),
            "language": self._resolve_language(project_id, config),
        }

    def save_output(self, project_id: str, data: Dict[str, Any]) -> Path:
        """Write the SRT file and the JSON output."""
        srt_path = Path(data["srt_path"])
        srt_path.parent.mkdir(parents=True, exist_ok=True)
        write_srt(data["_entries"], srt_path)

        outputs = self.get_outputs_path(project_id)
        outputs.mkdir(parents=True, exist_ok=True)
        json_path = outputs / "transcribe_output.json"
        payload = {k: v for k, v in data.items() if not k.startswith("_")}
        payload["entries"] = len(data["_entries"])
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)

        return srt_path

    def validate(self, config: Optional[Dict[str, Any]] = None) -> bool:
        """Validate the transcribe configuration."""
        return True

    # ── Internals ─────────────────────────────────────────────────────────

    def _build_output(self, srt_path: str, entries: List[SRTEntry],
                      language: str, device: str, audio_path: str,
                      backend: str = "local", **extra: Any) -> Dict[str, Any]:
        out = {
            "status": "success",
            "srt_path": srt_path,
            "entries": len(entries),
            "language": language,
            "device": device,
            "audio_path": audio_path,
            "backend": backend,
            "_entries": entries,
        }
        out.update(extra)
        return out

    def _find_narration_audio(self, project_id: str, config: Dict[str, Any]) -> Path:
        """Resolve the narration audio path.

        Priority:
          1. ``config["narration_audio_path"]``
          2. First entry in ``ingest_output.json`` ``narration_audio_files``
          3. First entry in ``ingest_output.json`` ``narration_audio_path``
          4. Glob ``projects/<id>/data/narration*.{m4a,mp3,wav,flac,ogg}``
        """
        # 1. Explicit config
        audio = config.get("narration_audio_path")
        if audio:
            p = Path(audio)
            if p.exists():
                return p
            raise StageExecutionError(
                f"Configured narration audio path does not exist: {p}"
            )

        # 2./3. Ingest output
        ingest_path = self.get_outputs_path(project_id) / "ingest_output.json"
        if ingest_path.exists():
            try:
                with open(ingest_path, "r", encoding="utf-8") as f:
                    ingest = json.load(f)
            except Exception:
                ingest = {}
            for candidate in (ingest.get("narration_audio_files") or []):
                p = Path(candidate)
                if p.exists():
                    return p
            single = ingest.get("narration_audio_path")
            if single:
                p = Path(single)
                if p.exists():
                    return p

        # 4. Glob
        data_path = self.get_data_path(project_id)
        if data_path.exists():
            for ext in _AUDIO_EXTS:
                matches = sorted(data_path.glob(f"narration*{ext}"))
                if matches:
                    return matches[0]

        raise StageExecutionError(
            f"No narration audio file found for project '{project_id}'. "
            f"Place an .m4a/.mp3/.wav/.flac/.ogg file in {data_path} "
            f"or provide it in ingest_output.json."
        )

    def _resolve_language(self, project_id: str, config: Dict[str, Any]) -> str:
        """Resolve the transcription language (default 'fa')."""
        lang = config.get("language")
        if lang:
            return lang
        cfg_path = self.get_configs_path(project_id) / "project.json"
        if cfg_path.exists():
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    proj = json.load(f)
                opts = proj.get("options") or {}
                if opts.get("language"):
                    return opts["language"]
                # Fall back to the movie language as a hint.
                if proj.get("movie_language"):
                    return proj["movie_language"]
            except Exception:
                pass
        return "fa"

    def _load_model(self, device: str, compute_type: str):
        """Load a faster-whisper model with safe import handling."""
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise StageExecutionError(
                "faster-whisper is not installed. Install it with:\n"
                "    pip install faster-whisper\n"
                "For GPU acceleration, also install a CUDA build of torch:\n"
                "    pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu121"
            )

        logger.info(
            "Loading faster-whisper model '%s' on device=%s compute_type=%s",
            self.model_size, device, compute_type,
        )

        try:
            return WhisperModel(self.model_size, device=device, compute_type=compute_type)
        except Exception as e:
            # If the requested device failed (e.g. CUDA init error on a
            # non-CUDA machine), retry once on CPU before giving up.
            if device != "cpu":
                logger.warning(
                    "Failed to load whisper model on %s (%s). Retrying on CPU.",
                    device, e,
                )
                return WhisperModel(self.model_size, device="cpu",
                                    compute_type="int8" if compute_type != "float32" else "float32")
            raise StageExecutionError(
                f"Failed to load faster-whisper model '{self.model_size}': {e}"
            )
