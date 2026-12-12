"""Reusable end-to-end pipeline pieces.

Shared by the standalone scripts (``run_chef_full.py``) and the web service
(``api/jobs``).  Nothing here is Chef-specific except the paths passed in by
the caller.
"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

LogFn = Callable[[str], None]


def log_stdout(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def ffprobe_duration(path) -> float:
    """Media duration in seconds via ffprobe (raises on failure)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True, timeout=120,
    ).stdout
    return float(json.loads(out)["format"]["duration"])


# ──────────────────────────────────────────────────────────────────────────────
# Embeddings
# ──────────────────────────────────────────────────────────────────────────────

def embed_text(
    text: str,
    base_url: str,
    api_key: str,
    model: str,
    max_retries: int = 10,
    log: LogFn = log_stdout,
) -> List[float]:
    """Single-text embedding via the LiteLLM ``/v1/embeddings`` endpoint."""
    payload = json.dumps({"model": model, "input": [text]}).encode("utf-8")
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(
                f"{base_url}/v1/embeddings",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode("utf-8"))["data"][0]["embedding"]
        except Exception as e:  # noqa: BLE001 — retried with backoff
            wait = min(30, 2 * (attempt + 1))
            if attempt == 0 or (attempt + 1) % 5 == 0:
                log(f"    Embed error (attempt {attempt + 1}/{max_retries}): {e}, retry in {wait}s")
            time.sleep(wait)
    raise RuntimeError(f"Embedding failed after {max_retries} attempts")


# ──────────────────────────────────────────────────────────────────────────────
# Search (narration chunks -> vector DB)
# ──────────────────────────────────────────────────────────────────────────────

def search_narration(
    narration_srt,
    collection_name: str,
    *,
    qdrant_url: str,
    qdrant_key: str,
    embed_url: str,
    embed_key: str,
    embed_model: str,
    dimension: int = 1024,
    n_results: int = 3,
    checkpoint_path: Optional[Path] = None,
    log: LogFn = log_stdout,
) -> List[Dict]:
    """Search every 3-sentence narration chunk against a movie collection.

    Returns the flat match list (one entry per chunk x rank) — the same shape
    the standalone scripts have always written to ``search_*.json``.
    """
    from src.utils.srt_parser import parse_srt_file
    from src.core.chunking import chunk_srt_entries_3_sentence
    from src.adapters.qdrant_adapter import QdrantAdapter

    log(f"  Search: {Path(narration_srt).name} -> {collection_name}")
    entries = parse_srt_file(Path(narration_srt))
    chunks = chunk_srt_entries_3_sentence(entries)
    total = len(chunks)
    db = QdrantAdapter(collection_name=collection_name, url=qdrant_url,
                       api_key=qdrant_key, dimension=dimension)

    all_matches: List[Dict] = []
    start_idx = 0
    if checkpoint_path is not None and Path(checkpoint_path).exists():
        ckpt = json.loads(Path(checkpoint_path).read_text(encoding="utf-8"))
        all_matches = ckpt["matches"]
        start_idx = ckpt["count"]
        log(f"    Resuming search from {start_idx}/{total}")

    t0 = time.time()
    for i in range(start_idx, total):
        chunk = chunks[i]
        center = chunk.entries[len(chunk.entries) // 2] if chunk.entries else None
        nt = center.start_time if center else chunk.start_time
        qe = embed_text(chunk.text, embed_url, embed_key, embed_model, log=log)
        res = db.query(embedding=qe, n_results=n_results)
        for j, hit in enumerate(res):
            md = hit.get("metadata") or {}
            all_matches.append({
                "segment_id": hit.get("id"),
                "start_time": md.get("start_time"),
                "end_time": md.get("end_time"),
                "similarity_score": hit.get("score"),
                "narration_text": chunk.text,
                "narration_file_id": Path(narration_srt).stem,
                "narration_time": nt,
                "chunk_index": i,
                "result_rank": j,
            })
        if (i + 1) % 25 == 0 and checkpoint_path is not None:
            Path(checkpoint_path).write_text(
                json.dumps({"count": i + 1, "matches": all_matches}, ensure_ascii=False),
                encoding="utf-8")
            elapsed = time.time() - t0
            rate = (i + 1 - start_idx) / elapsed if elapsed > 0 else 0
            eta = (total - i - 1) / rate if rate > 0 else 0
            log(f"    Searched {i + 1}/{total} ({rate:.2f}/s, ETA {eta / 60:.1f}min)")

    if checkpoint_path is not None:
        Path(checkpoint_path).write_text(
            json.dumps({"count": total, "matches": all_matches}, ensure_ascii=False),
            encoding="utf-8")
        Path(checkpoint_path).unlink(missing_ok=True)
    log(f"    {len(all_matches)} matches in {time.time() - t0:.0f}s ({total} chunks)")
    return all_matches


def load_search_results(path) -> List[Dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def count_points(collection: str, qdrant_url: str, qdrant_key: str) -> int:
    from qdrant_client import QdrantClient
    c = QdrantClient(url=qdrant_url, api_key=qdrant_key)
    return c.count(collection, exact=True).count


def build_matches_by_narration(narration_srt, matches: List[Dict]
                               ) -> Tuple[list, Dict[int, List]]:
    """Map flat search results back to narration-entry index buckets,
    rank-sorted by similarity (identical to the previous run scripts)."""
    from src.utils.srt_parser import parse_srt_file
    from src.core.matching import Match

    entries = parse_srt_file(Path(narration_srt))
    entries.sort(key=lambda e: e.start_time)
    mbn: Dict[int, List] = {}
    for m in matches:
        nt = m.get("narration_time", 0.0)
        ei = 0
        for i, e in enumerate(entries):
            if e.start_time <= nt <= e.end_time:
                ei = i
                break
        mbn.setdefault(ei, []).append(Match(
            segment_id=m["segment_id"],
            start_time=m["start_time"],
            end_time=m["end_time"],
            similarity_score=m["similarity_score"],
            narration_text=m.get("narration_text", ""),
            narration_time=nt,
            narration_file_id=m.get("narration_file_id"),
        ))
    for idx in mbn:
        mbn[idx].sort(key=lambda m: m.similarity_score, reverse=True)
    return entries, mbn


# ──────────────────────────────────────────────────────────────────────────────
# Render + lightweight transcodes
# ──────────────────────────────────────────────────────────────────────────────

def render_timeline(timeline_path, narration_audio, output_path, log: LogFn = log_stdout) -> Path:
    """Render a timeline JSON (with narration overridden) via FFmpegAdapter."""
    from src.contracts.models.timeline import Timeline
    from src.adapters.ffmpeg_adapter import FFmpegAdapter

    data = json.loads(Path(timeline_path).read_text(encoding="utf-8"))
    data["narration"] = str(narration_audio)
    data["output"] = str(output_path)
    tl = Timeline(**data)
    ff = FFmpegAdapter()
    if not ff.check_ffmpeg_available():
        raise RuntimeError("ffmpeg not available in this environment")
    log(f"    Render {Path(timeline_path).name} -> {output_path} "
        f"({len(tl.segments)} segments, narration={Path(str(narration_audio)).name})")
    ff.cut_and_concat_video(tl, overwrite=True)
    return Path(output_path)


def light_bitrate_plan(cap_mb: float, dur: float, audio_kbps: int = 32
                       ) -> Tuple[int, int, int]:
    """Compute the encoding plan for a review file below ``cap_mb`` MB.

    Returns ``(video_kbps, height, total_budget_kbps)``.  The total budget is
    derived from the *real* duration:
    ``cap_mb * 1 MiB/MB * 8 bit / dur`` gives **bit/s**; dividing by 1000
    converts it to **kbit/s** (the unit ffmpeg's ``-b:v <n>k`` expects).
    (Regression guard: the pre-fix code forgot the ``/ 1000`` and passed a
    bps value as kbps - a 1000x bitrate - producing 400 MB+ "light" files.)
    """
    total_kbps = (cap_mb * 1048576 * 8.0) / dur / 1000.0  # kbit/s, NOT bps
    vbit = int((total_kbps - audio_kbps - 2.0) * 0.95)
    vbit = max(30, vbit)
    height = 240 if vbit >= 45 else 180
    return vbit, height, int(total_kbps)


def make_light(src, dst, cap_mb: float = 19.5, log: LogFn = log_stdout) -> Tuple[Path, float]:
    """Transcode *src* to a review file strictly smaller than ``cap_mb`` MB.

    Bitrate is derived from the real duration so the result fits the cap;
    resolution steps down 240p -> 180p when the video budget gets tiny.
    """
    src, dst = Path(src), Path(dst)
    dur = ffprobe_duration(src)
    vbit, height, total_kbps = light_bitrate_plan(cap_mb, dur)

    def _encode(vbit_: int, height_: int) -> None:
        cmd = [
            "ffmpeg", "-y", "-v", "error", "-i", str(src),
            "-vf", f"scale=-2:{height_}",
            "-c:v", "libx264", "-preset", "veryfast",
            "-b:v", f"{vbit_}k",
            "-maxrate", f"{int(vbit_ * 1.4)}k",
            "-bufsize", f"{int(vbit_ * 2.4)}k",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "32k", "-ac", "1", "-ar", "44100",
            "-movflags", "+faststart", str(dst),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg light transcode failed: {r.stderr[-500:]}")

    log(f"    Light {src.name}: dur={dur:.0f}s budget={total_kbps}kbps "
        f"v={vbit}k @ {height}p")
    _encode(vbit, height)
    size = dst.stat().st_size
    if size > cap_mb * 1048576:  # one safety pass at a lower bitrate
        vbit2 = max(25, int(vbit * (cap_mb * 1048576 / size) * 0.9))
        log(f"    Light pass 2 (was {size / 1048576:.2f}MB): v={vbit2}k")
        _encode(vbit2, height)
        size = dst.stat().st_size
    return dst, size / 1048576


def srt_script_stats(text: str) -> Dict:
    """Detect dominant script of a text sample (for language documentation)."""
    arabic = sum(1 for c in text if "\u0600" <= c <= "\u06FF")
    latin = sum(1 for c in text if "a" <= c.lower() <= "z")
    if not text.strip():
        label = "EMPTY"
    elif arabic > latin * 2:
        label = "FA-PERSIAN(ARABIC-SCRIPT)"
    elif latin > arabic * 2:
        label = "EN-ENGLISH(LATIN-SCRIPT)"
    else:
        label = "MIXED"
    return {"arabic_chars": arabic, "latin_chars": latin, "script": label}


def srt_first_last(srt_path) -> Dict:
    """First/last timestamps + entry count + script hint of an SRT file."""
    from src.utils.srt_parser import parse_srt_file

    entries = parse_srt_file(Path(srt_path))
    if not entries:
        return {"entries": 0}
    text = "\n".join(e.text or "" for e in entries[:20])
    return {
        "entries": len(entries),
        "first_start": round(entries[0].start_time, 3),
        "last_end": round(max(e.end_time for e in entries), 3),
        "minutes": round(max(e.end_time for e in entries) / 60.0, 2),
        "script_hint": srt_script_stats(text)["script"],
    }
