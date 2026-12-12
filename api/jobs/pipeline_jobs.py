"""Job implementations for the Filmer web service (the 0→100% flow).

Each job function has the signature

    fn(project_id: str, params: dict, job: Job, log: LogFn) -> dict

and returns a JSON-serializable result stored in the job record.

Implemented jobs
----------------
transcribe_narration   narration audio -> SRT (ASR; per-narration subtitling)
generate_movie_srt     movie video -> SRT (ASR; extracts 16 kHz mono audio)
index_movie            movie SRT -> embeddings -> Qdrant (batched, 200/batch)
search_narration       narration SRT x collection -> search results JSON
build_timeline         search results -> timeline JSON + scene-repeat stats
render                 timeline -> final video (+ optional lightweight copy)
render_full            one-click output: search + timeline + render (+ light)
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}
AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".flac", ".ogg", ".aac"}
SRT_EXTS = {".srt"}


# ──────────────────────────────────────────────────────────────────────────────
# Config access (no secrets; keys come from the environment)
# ──────────────────────────────────────────────────────────────────────────────

def _load_settings() -> Dict[str, Any]:
    path = CONFIG_DIR / "settings.json"
    data: Dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
    return data


def projects_root() -> Path:
    return Path(_load_settings().get("projects_root", "/app/projects"))


def project_dir(project_id: str) -> Path:
    return projects_root() / project_id


def _effective_settings(project_id: Optional[str] = None) -> Dict[str, Any]:
    """Global settings merged with per-project overrides (normalized).

    Per-project overrides live in ``<projects_root>/<project_id>/settings.json``
    (managed by ``GET/POST /api/projects/{id}/settings``).  Keys stored in the
    override file are already normalized (nulls are never stored), so a plain
    dict merge is safe; ``normalize_settings`` re-validates the merged result.
    """
    from api.models import normalize_settings
    s = _load_settings()
    if project_id:
        override = project_dir(project_id) / "settings.json"
        if override.exists():
            try:
                data = json.loads(override.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    s.update(data)
            except (json.JSONDecodeError, OSError):
                pass
    return normalize_settings(s)


def _qdrant_cfg() -> Dict[str, str]:
    data: Dict[str, Any] = {}
    p = CONFIG_DIR / "qdrant.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
    import os
    return {
        "url": str(data.get("url", "http://localhost:6333")),
        "api_key": os.environ.get(str(data.get("api_key_env", "QDRANT_API_KEY")), "") or None,
        "dim": int(data.get("embedding_dim", 1024)),
    }


def _embed_cfg() -> Dict[str, Any]:
    import os
    s = _load_settings()
    model = str(s.get("embedding_model", ""))
    base = str(s.get("litellm_base_url", ""))
    if model.startswith("litellm:"):
        model = model.split(":", 1)[1]
    return {
        "base_url": base,
        "api_key": os.environ.get("LITELLM_API_KEY", ""),
        "model": model,
        "dim": int(s.get("embedding_dim", 1024)),
    }


def _asr_adapter():
    from src.adapters.asr_adapter import ASRAdapter, load_asr_config
    return ASRAdapter(load_asr_config(CONFIG_DIR / "asr.json"))


def _find_audio(project_id: str) -> Path:
    d = project_dir(project_id)
    cands = [p for p in sorted(d.iterdir()) if p.suffix.lower() in VIDEO_EXTS]
    if not cands:
        raise RuntimeError(f"no movie video found in {d} — upload the movie first")
    return cands[0]


def _find_movie_srt(project_id: str) -> Path:
    d = project_dir(project_id)
    cands = [p for p in sorted(d.iterdir()) if p.suffix.lower() in SRT_EXTS]
    if not cands:
        raise RuntimeError(f"no movie SRT found in {d} — upload or generate one first")
    return cands[0]


def _find_narration(project_id: str, narration_id: str) -> Path:
    d = project_dir(project_id) / "narrations"
    p = d / narration_id
    if not p.exists():
        raise RuntimeError(f"narration '{narration_id}' not found in {d}")
    return p


def _find_narration_srt(project_id: str, narration_id: str) -> Path:
    return _find_narration(project_id, narration_id).with_suffix(".srt")


def _stem(name: str) -> str:
    """Safe stem for a narration id (bare names stay unchanged)."""
    s = Path(str(name)).stem
    return s or str(name)


def _check_narration_srt(project_id: str, narration_id: str) -> Path:
    p = _find_narration_srt(project_id, narration_id)
    if not p.exists():
        raise RuntimeError(
            f"narration '{narration_id}' has no SRT yet — "
            f"run a transcribe_narration job first")
    return p


def _ffprobe_duration(p) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
        capture_output=True, text=True, check=True, timeout=120).stdout
    return float(out.strip())


# ──────────────────────────────────────────────────────────────────────────────
# Jobs
# ──────────────────────────────────────────────────────────────────────────────

def job_transcribe_narration(project_id: str, params: Dict[str, Any], job, log) -> Dict[str, Any]:
    """ASR one narration audio -> SRT (one-by-one narration subtitling)."""
    from src.pipeline import srt_script_stats
    narration_id = str(params["narration_id"])
    language = str(params.get("language", "auto"))
    audio = _find_narration(project_id, narration_id)
    srt = audio.with_suffix(".srt")
    log(f"transcribe narration {audio.name} (language={language})")
    adapter = _asr_adapter()
    res = adapter.transcribe_to_srt(audio, srt, language=language)
    text = "\n".join(line for line in srt.read_text(encoding="utf-8", errors="replace").splitlines()[:20])
    script = srt_script_stats(text)["script"]
    log(f"transcription done: {res['entries']} entries, service={res.get('service')}, "
        f"reported_language={res.get('language')!r}, script={script}")
    return {
        "narration_id": narration_id,
        "audio": str(audio),
        "srt": str(srt),
        "entries": res["entries"],
        "service": res.get("service"),
        "reported_language": res.get("language"),
        "script": script,
    }


def job_generate_movie_srt(project_id: str, params: Dict[str, Any], job, log) -> Dict[str, Any]:
    """ASR the movie video (16 kHz mono extraction) -> movie SRT."""
    from src.pipeline import srt_script_stats
    language = str(params.get("language", "auto"))
    movie = _find_audio(project_id)
    srt = project_dir(project_id) / f"{movie.stem}.srt"
    audio = project_dir(project_id) / f".{movie.stem}_asr16k.mp3"
    log(f"extracting 16kHz mono audio from {movie.name} ...")
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(movie), "-vn", "-ac", "1",
         "-ar", "16000", "-c:a", "libmp3lame", "-q:a", "4", str(audio)],
        capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"audio extraction failed: {r.stderr[-400:]}")
    try:
        log(f"ASR {audio.name} (language={language}) — this can take a long time")
        adapter = _asr_adapter()
        res = adapter.transcribe_to_srt(audio, srt, language=language)
        text = "\n".join(srt.read_text(encoding="utf-8", errors="replace").splitlines()[:20])
        script = srt_script_stats(text)["script"]
        log(f"movie SRT done: {res['entries']} entries, script={script}")
        return {"movie": str(movie), "srt": str(srt), "entries": res["entries"],
                "service": res.get("service"), "reported_language": res.get("language"),
                "script": script}
    finally:
        audio.unlink(missing_ok=True)


def job_index_movie(project_id: str, params: Dict[str, Any], job, log) -> Dict[str, Any]:
    """Index the movie SRT: chunks -> embeddings -> Qdrant (batch 200)."""
    from src.utils.srt_parser import parse_srt_file
    from src.core.chunking import chunk_srt_entries_3_sentence
    from src.adapters.qdrant_adapter import QdrantAdapter
    from src.pipeline import embed_text

    language = str(params.get("language", "en"))
    collection = str(params.get("collection", f"{project_id}_{language}"))
    batch = int(params.get("batch_size", 200))
    q = _qdrant_cfg()
    e = _embed_cfg()
    if not e["base_url"] or not e["api_key"]:
        raise RuntimeError("embedding endpoint not configured "
                           "(settings.litellm_base_url / LITELLM_API_KEY)")
    srt = _find_movie_srt(project_id)
    log(f"indexing {srt.name} -> collection '{collection}' (dim={q['dim']})")
    entries = parse_srt_file(srt)
    chunks = chunk_srt_entries_3_sentence(entries)
    log(f"{len(chunks)} chunks to embed")

    db = QdrantAdapter(collection_name=collection, url=q["url"],
                       api_key=q["api_key"], dimension=q["dim"])
    t0 = time.time()
    n = 0
    for i in range(0, len(chunks), batch):
        part = chunks[i:i + batch]
        ids, texts, vecs, metas = [], [], [], []
        for ch in part:
            ids.append(f"{ch.start_time:.3f}_{ch.end_time:.3f}")
            texts.append(ch.text)
            vecs.append(embed_text(ch.text, e["base_url"], e["api_key"], e["model"], log=log))
            metas.append({"start_time": ch.start_time, "end_time": ch.end_time,
                          "language": language})
        db.upsert_chunks(texts, vecs, metas, ids)
        n += len(part)
        log(f"  indexed {n}/{len(chunks)}")
    log(f"indexing done in {time.time() - t0:.0f}s")
    return {"collection": collection, "chunks": len(chunks), "srt": str(srt),
            "seconds": round(time.time() - t0, 1)}


def job_search_narration(project_id: str, params: Dict[str, Any], job, log) -> Dict[str, Any]:
    """Search a narration SRT against a movie collection."""
    from src.pipeline import search_narration, count_points
    narration_id = str(params["narration_id"])
    language = str(params.get("language", "en"))
    collection = str(params.get("collection", f"{project_id}_{language}"))
    n_results = int(params.get("n_results", 3))
    srt = _check_narration_srt(project_id, narration_id)
    q = _qdrant_cfg()
    e = _embed_cfg()
    if not e["base_url"] or not e["api_key"]:
        raise RuntimeError("embedding endpoint not configured")
    cnt = count_points(collection, q["url"], q["api_key"])
    log(f"collection '{collection}' has {cnt} points")
    if cnt == 0:
        raise RuntimeError(f"collection '{collection}' is empty — index the movie SRT first")
    out = project_dir(project_id) / f"search_{_stem(narration_id)}_{language}.json"
    matches = search_narration(
        srt, collection,
        qdrant_url=q["url"], qdrant_key=q["api_key"],
        embed_url=e["base_url"], embed_key=e["api_key"],
        embed_model=e["model"], dimension=q["dim"], n_results=n_results, log=log,
    )
    out.write_text(json.dumps(matches, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"search saved to {out.name} ({len(matches)} matches)")
    return {"collection": collection, "narration_id": narration_id,
            "file": str(out), "matches": len(matches),
            "chunks": len({m["chunk_index"] for m in matches})}


def _timeline_options(project_id: str, params: Dict[str, Any]):
    from src.contracts.models.timeline import TimelineOptions
    s = _effective_settings(project_id)
    p = params
    return TimelineOptions(
        max_duration=float(p["max_duration"]) if p.get("max_duration") else None,
        similarity_threshold=float(p.get("similarity_threshold", s.get("similarity_threshold", 0.75))),
        max_scene_repeats=int(p.get("max_scene_repeats", s.get("max_scene_repeats", 2))),
        segment_duration_mode=p.get("segment_duration_mode", s.get("segment_duration_mode")),
        segment_duration_fixed=float(p.get("segment_duration_fixed", s.get("segment_duration_fixed", 5.0))),
        segment_duration_seed=p.get("segment_duration_seed", s.get("segment_duration_seed")),
    )


def _stats_for(project_id: str, srt, matches, params: Dict[str, Any]) -> Dict[str, Any]:
    from src.pipeline import build_matches_by_narration
    from src.core.timeline_stats import replay_selection_stats
    entries, mbn = build_matches_by_narration(srt, matches)
    s = _effective_settings(project_id)
    _, stats = replay_selection_stats(
        entries, mbn,
        cap=int(params.get("max_scene_repeats") or s.get("max_scene_repeats") or 2),
        interval_seconds=float(params.get("interval_seconds", 4.0)),
        min_time_gap=float(params.get("min_time_gap", 30.0)),
    )
    return stats


def job_build_timeline(project_id: str, params: Dict[str, Any], job, log) -> Dict[str, Any]:
    """Build a timeline JSON (+ scene-repeat stats) from search results."""
    from src.pipeline import build_matches_by_narration
    from src.core.timeline_stats import replay_selection_stats, scene_usage_report
    from src.core.timeline_builder import build_timeline_for_narration_intervals, save_timeline_json

    narration_id = str(params["narration_id"])
    language = str(params.get("language", "en"))
    movie = _find_audio(project_id)
    srt = _check_narration_srt(project_id, narration_id)
    search_file = project_dir(project_id) / f"search_{_stem(narration_id)}_{language}.json"
    if not search_file.exists():
        raise RuntimeError(f"search results not found: {search_file.name} — run search first")
    matches = json.loads(search_file.read_text(encoding="utf-8"))
    entries, mbn = build_matches_by_narration(srt, matches)
    opts = _timeline_options(project_id, params)
    narr_audio = _find_narration(project_id, narration_id)
    out_tl = project_dir(project_id) / f"timeline_{_stem(narration_id)}_{language}.json"
    log(f"building timeline: {len(entries)} entries, "
        f"mode={opts.segment_duration_mode}, cap={opts.max_scene_repeats}, max_duration={opts.max_duration}")
    tl = build_timeline_for_narration_intervals(
        narration_entries=entries, matches_by_narration=mbn,
        input_video_path=str(movie), narration_audio_path=str(narr_audio),
        output_video_path=str(project_dir(project_id) / f"final_{_stem(narration_id)}_{language}.mp4"),
        interval_seconds=float(params.get("interval_seconds", 4.0)),
        min_time_gap=float(params.get("min_time_gap", 30.0)),
        project_id=f"{project_id}_{narration_id.stem}_{language}",
        options=opts,
    )
    save_timeline_json(tl, out_tl)
    _, stats = replay_selection_stats(
        entries, mbn, cap=opts.max_scene_repeats,
        interval_seconds=float(params.get("interval_seconds", 4.0)),
        min_time_gap=float(params.get("min_time_gap", 30.0)),
    )
    scene = scene_usage_report(tl.segments)
    log(f"timeline: {len(tl.segments)} segments, max_scene_repeats_observed="
        f"{scene['max_scene_repeats_observed']}")
    return {
        "timeline": str(out_tl), "segments": len(tl.segments),
        "scene_repeat_stats": stats, "scene_usage_final": scene,
        "final_cap_stats": (tl.metadata.final_cap_stats if tl.metadata else None),
    }


def job_render(project_id: str, params: Dict[str, Any], job, log) -> Dict[str, Any]:
    """Render a timeline into a final video (+ optional lightweight copy)."""
    from src.pipeline import render_timeline, make_light
    s = _effective_settings(project_id)
    timeline_file = Path(str(params["timeline_file"]))
    if not timeline_file.is_absolute():
        timeline_file = project_dir(project_id) / timeline_file
    if not timeline_file.exists():
        raise RuntimeError(f"timeline not found: {timeline_file}")
    out_name = str(params.get("output_name", timeline_file.stem.replace("timeline_", "final_") + ".mp4"))
    out = project_dir(project_id) / "outputs" / out_name
    out.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(timeline_file.read_text(encoding="utf-8"))
    narr = data.get("narration")
    if not narr or not Path(str(narr)).exists():
        raise RuntimeError(f"narration audio missing for timeline: {narr}")
    t0 = time.time()
    full_out = render_timeline(timeline_file, narr, out, log=log)
    size = full_out.stat().st_size / 1048576
    dur = _ffprobe_duration(full_out)
    result = {"video": str(full_out), "size_mb": round(size, 2), "duration_s": round(dur, 2),
              "seconds": round(time.time() - t0, 1)}
    if params.get("make_light", True):
        cap = float(s.get("light_output_max_mb", 19.5))
        t0 = time.time()
        light_out, light_mb = make_light(full_out, out.with_name(out.stem + "_light.mp4"),
                                         cap_mb=cap, log=log)
        result["light_video"] = str(light_out)
        result["light_size_mb"] = round(light_mb, 2)
        result["light_duration_s"] = round(_ffprobe_duration(light_out), 2)
    return result


def job_render_full(project_id: str, params: Dict[str, Any], job, log) -> Dict[str, Any]:
    """One-click output request: search + timeline + render (+ light)."""
    log("render_full: search -> timeline -> render")
    s1 = job_search_narration(project_id, params, job, log)
    s2 = job_build_timeline(project_id, params, job, log)
    p = dict(params)
    p["timeline_file"] = s2["timeline"]
    p["make_light"] = params.get("make_light", True)
    s3 = job_render(project_id, p, job, log)
    s3["search"] = s1
    s3["timeline_info"] = {k: v for k, v in s2.items() if k != "scene_repeat_stats"}
    s3["scene_repeat_stats"] = s2["scene_repeat_stats"]
    s3["scene_usage_final"] = s2["scene_usage_final"]
    return s3


# Dispatch table (job type -> function).  Tests may monkeypatch entries.
JOB_FUNCS: Dict[str, Any] = {
    "transcribe_narration": job_transcribe_narration,
    "generate_movie_srt": job_generate_movie_srt,
    "index_movie": job_index_movie,
    "search_narration": job_search_narration,
    "build_timeline": job_build_timeline,
    "render": job_render,
    "render_full": job_render_full,
}
