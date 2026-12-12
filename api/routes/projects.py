"""Project / upload / file / output management routes (the 0→100% web flow).

Covers user scenarios 1–3:
  * create a project (movie + language),
  * upload the movie video (``POST /{id}/movie``),
  * upload or generate a movie SRT (``POST /{id}/srt``, ``POST /{id}/srt/generate``),
  * upload narrations one by one (``POST /{id}/narrations``) — each narration
    auto-queues a ``transcribe_narration`` job that subtitles it,
  * list project files and rendered outputs.

All project data lives under ``<projects_root>/<project_id>/``::

    project.json            manifest (name, language, movie, srt, narrations)
    movie.mp4               uploaded movie video
    movie.srt               uploaded (or ASR-generated) movie subtitles
    narrations/<id>.m4a     uploaded narration audio
    narrations/<id>.srt     ASR subtitles for that narration
    search_*.json           narration search results (per narration+language)
    timeline_*.json         built timelines
    jobs.json               persisted async jobs
    outputs/*.mp4           rendered final videos (+ ``_light`` copies)
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from api.jobs import pipeline_jobs as pj
from api.jobs.registry import registry
from api.models import (
    FileEntry,
    FileListResponse,
    JobStatus,
    NarrationInfo,
    OutputFile,
    OutputListResponse,
    ProjectCreate,
    ProjectInfo,
    ProjectListResponse,
    ProjectSettingsResponse,
    SettingsPayload,
    UploadResponse,
)
from api.models import normalize_settings

router = APIRouter(prefix="/api/projects", tags=["projects"])

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}
AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".flac", ".ogg", ".aac"}
SRT_EXTS = {".srt"}


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _slug(value: str, maxlen: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value).strip()).strip("._")
    return s[:maxlen] or "item"


def _project_dir(project_id: str) -> Path:
    return pj.project_dir(project_id)


def require_project(project_id: str) -> Path:
    d = _project_dir(project_id)
    if not d.is_dir():
        raise HTTPException(status_code=404, detail=f"project not found: {project_id}")
    return d


def _manifest_path(project_id: str) -> Path:
    return _project_dir(project_id) / "project.json"


def load_manifest(project_id: str) -> Dict[str, Any]:
    p = _manifest_path(project_id)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_manifest(project_id: str, data: Dict[str, Any]) -> None:
    """Atomic manifest write (temp file + os.replace)."""
    p = _manifest_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".project.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _save_upload(upload: UploadFile, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as f:
        while True:
            chunk = upload.file.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)


def _mtime_str(p: Path) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime))


def _narration_infos(project_id: str, manifest: Dict[str, Any]) -> List[NarrationInfo]:
    infos: List[NarrationInfo] = []
    for nid in sorted((manifest.get("narrations") or {}).keys()):
        meta = manifest["narrations"].get(nid) or {}
        fname = meta.get("file", f"{nid}.m4a")
        p = _project_dir(project_id) / "narrations" / fname
        srt = p.with_suffix(".srt") if p.suffix else None
        size = meta.get("size_bytes")
        if size is None:
            size = p.stat().st_size if p.exists() else 0
        infos.append(NarrationInfo(
            id=nid,
            file=str(p),
            size_mb=round(int(size) / 1048576, 3),
            language=meta.get("language"),
            has_srt=bool(srt is not None and srt.exists()),
            srt=str(srt) if (srt is not None and srt.exists()) else None,
            created_at=meta.get("created_at"),
        ))
    return infos


def _project_info(project_id: str) -> ProjectInfo:
    d = _project_dir(project_id)
    m = load_manifest(project_id)
    registry.load_project(str(pj.projects_root()), project_id)
    jobs = registry.list_for_project(project_id)
    movie = m.get("movie")
    srt = m.get("srt")
    return ProjectInfo(
        id=project_id,
        name=m.get("name", project_id),
        language=m.get("language"),
        path=str(d),
        created_at=m.get("created_at"),
        movie=movie,
        srt=srt,
        narrations=_narration_infos(project_id, m),
        jobs_total=len(jobs),
        jobs_active=sum(1 for j in jobs if j.status in ("pending", "running")),
    )


def _kind_of(rel: Path, p: Path) -> str:
    if p.name == "jobs.json":
        return "jobs"
    if p.name == "project.json":
        return "manifest"
    parts = rel.parts
    if len(parts) == 1:
        if p.suffix.lower() in SRT_EXTS:
            return "movie_srt"
        if p.suffix.lower() in VIDEO_EXTS:
            return "movie"
        return "other"
    if parts[0] == "narrations":
        return "narration_srt" if p.suffix.lower() in SRT_EXTS else "narration"
    if parts[0] == "outputs":
        return "output"
    return "other"


# ──────────────────────────────────────────────────────────────────────────────
# Project CRUD
# ──────────────────────────────────────────────────────────────────────────────

@router.post("", response_model=ProjectInfo, status_code=201)
def create_project(payload: ProjectCreate) -> ProjectInfo:
    """Scenario 1a — create a project (base file + language)."""
    import uuid

    root = pj.projects_root()
    if payload.id:
        pid = _slug(payload.id)
    else:
        pid = f"{_slug(payload.name)}_{uuid.uuid4().hex[:6]}"
    d = root / pid
    if d.exists():
        raise HTTPException(status_code=409, detail=f"project id already exists: {pid}")
    d.mkdir(parents=True)
    (d / "narrations").mkdir(exist_ok=True)
    (d / "outputs").mkdir(exist_ok=True)
    manifest = {
        "id": pid,
        "name": payload.name,
        "language": payload.language,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "movie": None,
        "srt": None,
        "narrations": {},
    }
    save_manifest(pid, manifest)
    return _project_info(pid)


@router.get("", response_model=ProjectListResponse)
def list_projects() -> ProjectListResponse:
    """List all projects under the projects root."""
    root = pj.projects_root()
    projects: List[ProjectInfo] = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if d.is_dir() and (d / "project.json").exists():
                try:
                    projects.append(_project_info(d.name))
                except Exception:  # noqa: BLE001 — skip broken entries
                    continue
    return ProjectListResponse(projects_root=str(root), projects=projects)


@router.get("/{project_id}", response_model=ProjectInfo)
def get_project(project_id: str) -> ProjectInfo:
    require_project(project_id)
    return _project_info(project_id)


# ──────────────────────────────────────────────────────────────────────────────
# Uploads (movie / srt / narrations)
# ──────────────────────────────────────────────────────────────────────────────

@router.post("/{project_id}/movie", response_model=UploadResponse)
def upload_movie(
    project_id: str,
    file: UploadFile = File(...),
    language: Optional[str] = Form(default=None),
) -> UploadResponse:
    """Scenario 1b — upload the main movie video and set/confirm its language."""
    d = require_project(project_id)
    suffix = Path(file.filename or "").suffix.lower() or ".mp4"
    if suffix not in VIDEO_EXTS:
        raise HTTPException(
            status_code=422,
            detail=f"unsupported video extension '{suffix}' (allowed: {sorted(VIDEO_EXTS)})",
        )
    dst = d / f"movie{suffix}"
    _save_upload(file, dst)
    manifest = load_manifest(project_id)
    manifest["movie"] = dst.name
    if language:
        manifest["language"] = language
    save_manifest(project_id, manifest)
    return UploadResponse(
        project=project_id, kind="movie", file=str(dst),
        size_mb=round(dst.stat().st_size / 1048576, 2),
        language=manifest.get("language"), job=None,
    )


@router.post("/{project_id}/srt", response_model=UploadResponse)
def upload_srt(
    project_id: str,
    file: UploadFile = File(...),
    name: Optional[str] = Form(default=None),
) -> UploadResponse:
    """Scenario 2a — register a user-supplied movie SRT."""
    d = require_project(project_id)
    suffix = Path(file.filename or "").suffix.lower() or ".srt"
    if suffix not in SRT_EXTS:
        raise HTTPException(status_code=422, detail="only .srt files are accepted")
    stem = _slug(Path(name or file.filename or "movie").stem)
    dst = d / f"{stem}.srt"
    _save_upload(file, dst)
    manifest = load_manifest(project_id)
    # The manifest points at the *primary* movie SRT; keep the first one unless
    # a re-upload of the same stem happens (then overwrite).
    if not manifest.get("srt") or manifest.get("srt") == f"{stem}.srt":
        manifest["srt"] = dst.name
    save_manifest(project_id, manifest)
    return UploadResponse(
        project=project_id, kind="srt", file=str(dst),
        size_mb=round(dst.stat().st_size / 1048576, 3),
        language=manifest.get("language"), job=None,
    )


@router.post("/{project_id}/srt/generate", response_model=JobStatus, status_code=202)
def generate_srt(project_id: str) -> JobStatus:
    """Scenario 2b — no SRT given: ASR the movie (in its language) -> SRT job."""
    require_project(project_id)
    if not any(p.suffix.lower() in VIDEO_EXTS for p in _project_dir(project_id).iterdir()):
        raise HTTPException(status_code=409, detail="upload the movie video first")
    manifest = load_manifest(project_id)
    job = registry.create(
        project_id=project_id,
        type="generate_movie_srt",
        params={"language": manifest.get("language") or "auto"},
        projects_root=str(pj.projects_root()),
    )
    registry.submit(job, pj.JOB_FUNCS["generate_movie_srt"], str(pj.projects_root()))
    return JobStatus.from_job(job)


@router.post("/{project_id}/narrations", response_model=UploadResponse)
def upload_narration(
    project_id: str,
    file: UploadFile = File(...),
    narration_id: Optional[str] = Form(default=None),
    language: Optional[str] = Form(default=None),
    transcribe: bool = Form(default=True),
) -> UploadResponse:
    """Scenario 3 — receive one narration; auto-queue its ASR subtitling job.

    ``transcribe=false`` stores the audio without queueing the job (the client
    can then create the job explicitly via ``POST /{id}/jobs``).
    """
    d = require_project(project_id)
    suffix = Path(file.filename or "").suffix.lower() or ".m4a"
    if suffix not in AUDIO_EXTS:
        raise HTTPException(
            status_code=422,
            detail=f"unsupported audio extension '{suffix}' (allowed: {sorted(AUDIO_EXTS)})",
        )
    nid = _slug(narration_id or Path(file.filename or "narration").stem)
    base, i = nid, 2
    while (d / "narrations" / (nid + suffix)).exists():
        nid = f"{base}_{i}"
        i += 1
    dst = d / "narrations" / (nid + suffix)
    _save_upload(file, dst)

    manifest = load_manifest(project_id)
    if language is None:
        language = manifest.get("language")
    manifest.setdefault("narrations", {})[nid] = {
        "file": nid + suffix,
        "size_bytes": dst.stat().st_size,
        "language": language,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_manifest(project_id, manifest)

    job_status = None
    if transcribe:
        job = registry.create(
            project_id=project_id,
            type="transcribe_narration",
            params={"narration_id": nid, "language": language or "auto"},
            projects_root=str(pj.projects_root()),
        )
        registry.submit(job, pj.JOB_FUNCS["transcribe_narration"], str(pj.projects_root()))
        job_status = JobStatus.from_job(job)

    return UploadResponse(
        project=project_id, kind="narration", file=str(dst),
        size_mb=round(dst.stat().st_size / 1048576, 3),
        language=language, job=job_status,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Indexing (movie SRT -> embeddings -> Qdrant)
# ──────────────────────────────────────────────────────────────────────────────

@router.post("/{project_id}/index", response_model=JobStatus, status_code=202)
def index_movie(
    project_id: str,
    language: Optional[str] = Form(default=None),
    collection: Optional[str] = Form(default=None),
) -> JobStatus:
    """Queue the movie-indexing job (SRT -> embeddings -> Qdrant collection)."""
    require_project(project_id)
    manifest = load_manifest(project_id)
    lang = language or manifest.get("language") or "en"
    params: Dict[str, Any] = {"language": lang}
    if collection:
        params["collection"] = collection
    job = registry.create(
        project_id=project_id, type="index_movie", params=params,
        projects_root=str(pj.projects_root()),
    )
    registry.submit(job, pj.JOB_FUNCS["index_movie"], str(pj.projects_root()))
    return JobStatus.from_job(job)


# ──────────────────────────────────────────────────────────────────────────────
# Files / outputs listing
# ──────────────────────────────────────────────────────────────────────────────

# ---------------------------------------------------------------------------
# Per-project settings (overrides of the global config/settings.json)
# ---------------------------------------------------------------------------

def _project_settings_path(project_id: str) -> Path:
    return _project_dir(project_id) / "settings.json"


def _load_project_settings(project_id: str) -> Dict[str, Any]:
    p = _project_settings_path(project_id)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_project_settings(project_id: str, data: Dict[str, Any]) -> None:
    """Atomic per-project settings write (temp file + os.replace)."""
    p = _project_settings_path(project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".settings.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _effective_project_settings(project_id: str) -> Dict[str, Any]:
    """Global settings merged with the project overrides (normalized).

    Mirrors ``api.jobs.pipeline_jobs._effective_settings`` so the view returned
    by the endpoint is exactly what the job layer will use.
    """
    from api.app import _load_settings as _load_global_settings
    s = dict(_load_global_settings())
    s.update(_load_project_settings(project_id))
    return normalize_settings(s)


@router.get("/{project_id}/settings", response_model=ProjectSettingsResponse)
def get_project_settings(project_id: str) -> ProjectSettingsResponse:
    """Scenario 5 - per-project settings (max_scene_repeats, 3-7s duration mode...)."""
    require_project(project_id)
    return ProjectSettingsResponse(
        project_id=project_id,
        overrides=_load_project_settings(project_id),
        effective=_effective_project_settings(project_id),
    )


@router.post("/{project_id}/settings", response_model=ProjectSettingsResponse)
def set_project_settings(
    project_id: str, payload: SettingsPayload
) -> ProjectSettingsResponse:
    """Scenario 5 - update per-project settings overrides.

    Merge semantics: each explicitly-provided field overrides the global
    setting for this project; an explicit ``null`` (or an invalid value)
    removes the override so the key falls back to the global value.  The
    keys consumed by the timeline builder are ``max_scene_repeats`` and the
    3-7s segment-duration controls (``segment_duration_mode`` - ``random``
    draws 3-7s durations, ``segment_duration_seed``, ``segment_duration_fixed``).
    """
    require_project(project_id)
    overrides = _load_project_settings(project_id)
    for key, value in payload.as_dict().items():
        if value is None:
            overrides.pop(key, None)  # explicit null = back to global value
        else:
            overrides[key] = value
    overrides = normalize_settings(overrides)
    overrides = {k: v for k, v in overrides.items() if v is not None}
    _save_project_settings(project_id, overrides)
    return ProjectSettingsResponse(
        project_id=project_id,
        overrides=overrides,
        effective=_effective_project_settings(project_id),
    )


@router.get("/{project_id}/files", response_model=FileListResponse)
def list_files(project_id: str) -> FileListResponse:
    """List every file in the project (verifiable on-disk state)."""
    d = require_project(project_id)
    files: List[FileEntry] = []
    for p in sorted(d.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(d)
        if any(part.startswith(".") for part in rel.parts):
            continue
        files.append(FileEntry(
            name=rel.as_posix(),
            path=str(p),
            kind=_kind_of(rel, p),
            size_mb=round(p.stat().st_size / 1048576, 3),
            mtime=_mtime_str(p),
        ))
    return FileListResponse(project=project_id, files=files)


@router.get("/{project_id}/outputs", response_model=OutputListResponse)
def list_outputs(project_id: str) -> OutputListResponse:
    """List rendered final videos with size (MB) and duration (ffprobe)."""
    require_project(project_id)
    odir = _project_dir(project_id) / "outputs"
    outputs: List[OutputFile] = []
    if odir.is_dir():
        for p in sorted(odir.iterdir()):
            if p.is_file() and p.suffix.lower() in VIDEO_EXTS:
                duration: Optional[float] = None
                try:
                    duration = round(pj._ffprobe_duration(p), 2)
                except Exception:  # noqa: BLE001 — duration is best-effort
                    duration = None
                outputs.append(OutputFile(
                    name=p.name, path=str(p),
                    size_mb=round(p.stat().st_size / 1048576, 2),
                    duration_s=duration, mtime=_mtime_str(p),
                ))
    return OutputListResponse(project=project_id, outputs=outputs)
