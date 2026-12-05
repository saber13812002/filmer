"""Step-by-step GPU demo harness for the filer project.

Runs 5 demo steps one at a time and reports PASS/FAIL for each:

    Step 0  Pre-flight  (nvidia-smi, torch.cuda, ffmpeg -version)
    Step 1  Transcribe  (faster-whisper on films/narration/narration.m4a)
    Step 2  Ingest      (validate project files)
    Step 3  Index       (embed movie SRT chunks on GPU/CPU)
    Step 4  Search + Timeline  (top-3 candidates, timeline.json, alternative.json)
    Step 5  Render      (ffmpeg cut & concat)

The harness stops on the first failing step (unless you pass --only <step>
to re-run just that step).

Usage:
    python scripts/run_demo_gpu.py
    python scripts/run_demo_gpu.py --project-id demo_gpu --language fa --device cuda
    python scripts/run_demo_gpu.py --only 3 --srt-offset 1.0
    python scripts/run_demo_gpu.py --skip-preflight
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Add src to path
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from src.stages.ingest import IngestStage
from src.stages.index import IndexStage
from src.stages.search import SearchStage
from src.stages.timeline import TimelineStage
from src.stages.render import RenderStage
from src.stages.transcribe import TranscribeStage
from src.utils.srt_parser import parse_srt_file, SRTEntry
from src.utils.srt_writer import write_srt, srt_timestamp
from src.utils.logging_config import setup_logging


# ────────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────────

def _run(cmd, timeout=None):
    """Run a command, return (rc, stdout, stderr). Never raises."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {timeout}s"
    except FileNotFoundError as e:
        return -1, "", str(e)


def _file_size_mb(p: Path) -> float:
    try:
        return p.stat().st_size / (1024.0 * 1024.0)
    except OSError:
        return 0.0


def _print_header(n: int, title: str):
    print()
    print("=" * 72)
    print(f" STEP {n}  -  {title}")
    print("=" * 72)


def _print_pass(label: str, detail: str = ""):
    print(f"  \u2713 PASS  {label}" + (f"  ({detail})" if detail else ""))


def _print_fail(label: str, detail: str = ""):
    print(f"  \u2717 FAIL  {label}" + (f"  ({detail})" if detail else ""))


def _shift_srt(src: Path, dst: Path, offset: float):
    """Read an SRT, shift all times by offset seconds, and write to dst."""
    entries = parse_srt_file(src)
    shifted = [
        SRTEntry(
            index=e.index,
            start_time=max(0.0, e.start_time + offset),
            end_time=max(0.0, e.end_time + offset),
            text=e.text,
        )
        for e in entries
    ]
    write_srt(shifted, dst)


def _map_device(value: str) -> Optional[str]:
    return None if value in (None, "auto") else value


# ────────────────────────────────────────────────────────────────────────────
# Step implementations. Each returns (passed: bool, outputs: list[str],
# info: dict).
# ────────────────────────────────────────────────────────────────────────────

def step_preflight(args, project_id: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Step 0 - pre-flight checks. Never aborts the demo on GPU absence."""
    outputs: List[str] = []
    info: Dict[str, Any] = {}

    # nvidia-smi
    rc, out, err = _run(["nvidia-smi"], timeout=15)
    if rc == 0:
        _print_pass("nvidia-smi", "GPU driver present")
        info["gpu_present"] = True
        # Try to pull GPU model name (best-effort)
        for line in out.splitlines():
            if "NVIDIA" in line and ("GB" in line or "RTX" in line or "A100" in line or "V100" in line or "T4" in line):
                info["gpu_name"] = line.strip()
                break
    else:
        _print_fail("nvidia-smi", "not available - will fall back to CPU")
        info["gpu_present"] = False

    # torch.cuda
    torch_rc, torch_out, torch_err = _run(
        [sys.executable, "-c",
         "import torch; print(torch.cuda.is_available(), torch.version.cuda)"],
        timeout=60,
    )
    if torch_rc == 0:
        parts = torch_out.strip().split()
        cuda_ok = parts[0] if parts else "?"
        cuda_ver = parts[1] if len(parts) > 1 else "?"
        if cuda_ok == "True":
            _print_pass("torch.cuda.is_available()", f"True (CUDA {cuda_ver})")
            info["torch_cuda"] = True
        else:
            _print_fail("torch.cuda.is_available()", f"{cuda_ok} (CUDA {cuda_ver}) - CPU fallback")
            info["torch_cuda"] = False
    else:
        _print_fail("torch.cuda.is_available()", f"torch import failed: {torch_err.strip()[:200]}")
        info["torch_cuda"] = False

    # ffmpeg
    rc, out, err = _run(["ffmpeg", "-version"], timeout=15)
    if rc == 0:
        first = out.splitlines()[0] if out.strip() else "ok"
        _print_pass("ffmpeg -version", first)
        info["ffmpeg"] = True
    else:
        _print_fail("ffmpeg -version", "not found")
        info["ffmpeg"] = False

    # Pre-flight never "fails" the demo: it's informational.
    return True, outputs, info


def step_transcribe(args, project_id: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Step 1 - transcribe narration.m4a -> projects/<id>/data/narration.srt."""
    outputs: List[str] = []
    info: Dict[str, Any] = {}

    data_path = REPO_ROOT / "projects" / project_id / "data"
    data_path.mkdir(parents=True, exist_ok=True)

    # The audio we transcribe is films/narration/narration.m4a (synthetic, 180 s).
    audio = REPO_ROOT / "films" / "narration" / "narration.m4a"
    if not audio.exists():
        _print_fail("narration.m4a", f"missing: {audio}")
        return False, outputs, info

    # Copy the narration audio into the project data dir so the stage's
    # glob-based discovery can find it.
    dest_audio = data_path / "narration.m4a"
    shutil.copy2(audio, dest_audio)

    stage = TranscribeStage(
        project_root=REPO_ROOT,
        model_size=args.whisper_model,
        device=_map_device(args.device),
    )
    result = stage.run(project_id, config={
        "language": args.language,
        "narration_audio_path": str(dest_audio),
    })
    srt_path = Path(result["srt_path"])
    stage.save_output(project_id, result)
    outputs.append(str(srt_path))
    outputs.append(str(REPO_ROOT / "projects" / project_id / "outputs" / "transcribe_output.json"))

    entries_count = result.get("entries", 0)
    device = result.get("device", "?")
    info.update({"entries": entries_count, "device": device, "language": args.language})

    _print_pass("transcribe", f"entries={entries_count} device={device} language={args.language}")
    print(f"  SRT: {srt_path}")

    # Print first 3 entries
    if srt_path.exists():
        sample = parse_srt_file(srt_path)[:3]
        for i, e in enumerate(sample, 1):
            print(f"    [{i}] {srt_timestamp(e.start_time)} --> {srt_timestamp(e.end_time)}  {e.text[:60]}")

    return entries_count >= 1, outputs, info


def step_ingest(args, project_id: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Step 2 - run IngestStage."""
    outputs: List[str] = []
    info: Dict[str, Any] = {}

    stage = IngestStage(project_root=REPO_ROOT)
    result = stage.run(project_id)
    out_path = stage.save_output(project_id, result)
    outputs.append(str(out_path))

    validated = result.get("validated", False)
    info["validated"] = validated
    info["movie_srt"] = result.get("movie_srt_path")
    info["narration_srt"] = result.get("narration_srt_path")
    info["movie_video"] = result.get("movie_video_path")
    info["narration_audio"] = result.get("narration_audio_path")

    if validated:
        _print_pass("ingest", "validated=True")
        for k in ("movie_srt", "narration_srt", "movie_video", "narration_audio"):
            print(f"    {k}: {info[k]}")
    else:
        _print_fail("ingest", "validated=False")

    return validated, outputs, info


def step_index(args, project_id: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Step 3 - run IndexStage (with optional SRT offset)."""
    outputs: List[str] = []
    info: Dict[str, Any] = {}

    data_path = REPO_ROOT / "projects" / project_id / "data"

    # Apply SRT offset if requested (shifts movie.srt times).
    if args.srt_offset:
        src = REPO_ROOT / "films" / "input" / "3034981-0-FoxandHareSavetheForest-1080.srt"
        if not src.exists():
            # Fall back to any movie.srt already in the data dir.
            src = data_path / "movie.srt"
        if src.exists():
            _shift_srt(src, data_path / "movie.srt", args.srt_offset)
            print(f"  [offset] shifted movie.srt by {args.srt_offset}s -> {data_path / 'movie.srt'}")
        else:
            print(f"  [offset] source SRT not found ({src}); skipping offset")

    stage = IndexStage(
        project_root=REPO_ROOT,
        embedding_model=args.embedding_model,
        device=_map_device(args.device),
    )
    result = stage.run(project_id)
    out_path = stage.save_output(project_id, result)
    outputs.append(str(out_path))

    chunks = result.get("chunks_indexed", 0)
    info["chunks_indexed"] = chunks
    info["collection"] = result.get("collection_name")
    info["device"] = args.device

    if chunks > 0:
        _print_pass("index", f"chunks_indexed={chunks} device={args.device}")
    else:
        _print_fail("index", "chunks_indexed=0")

    return chunks > 0, outputs, info


def step_search_timeline(args, project_id: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Step 4 - run SearchStage then TimelineStage; verify timeline + alternative."""
    outputs: List[str] = []
    info: Dict[str, Any] = {}

    # 4a. Search
    search_stage = SearchStage(
        project_root=REPO_ROOT,
        embedding_model=args.embedding_model,
        device=_map_device(args.device),
    )
    search_result = search_stage.run(project_id)
    search_out = search_stage.save_output(project_id, search_result)
    outputs.append(str(search_out))
    n_matches = len(search_result.get("matches", []))
    info["search_matches"] = n_matches
    _print_pass("search", f"matches={n_matches}")

    # Print top-3 for a few narration chunks.
    matches = search_result.get("matches", [])
    seen_chunks = set()
    shown = 0
    for m in matches:
        ci = m.get("chunk_index")
        if ci in seen_chunks:
            continue
        seen_chunks.add(ci)
        rank = m.get("result_rank", 0)
        if rank == 0:
            print(f"\n  Narration chunk {ci} (t={m.get('narration_time'):.1f}s):")
            for r in (0, 1, 2):
                cand = next((x for x in matches
                             if x.get("chunk_index") == ci and x.get("result_rank") == r), None)
                if cand:
                    print(f"    rank {r}: score={cand['similarity_score']:.4f}  "
                          f"[{cand['start_time']:.1f}-{cand['end_time']:.1f}]  {cand['segment_id']}")
        if len(seen_chunks) >= 3:
            break

    # 4b. Timeline
    timeline_stage = TimelineStage(project_root=REPO_ROOT)
    timeline_result = timeline_stage.run(project_id)
    timeline_path = REPO_ROOT / "projects" / project_id / "outputs" / "timeline.json"
    outputs.append(str(timeline_path))
    alt_path = REPO_ROOT / "projects" / project_id / "outputs" / "alternative.json"
    outputs.append(str(alt_path))

    segments = timeline_result.get("segments", [])
    total = sum(max(0.0, s["end"] - s["start"]) for s in segments)
    info["segments"] = len(segments)
    info["total_duration"] = total
    info["max_duration"] = args.max_duration

    print(f"\n  Timeline: {len(segments)} segments, total duration {total:.1f}s")

    # Verify max_duration
    max_ok = True
    if args.max_duration is not None:
        if total <= args.max_duration:
            _print_pass("max_duration", f"total={total:.1f}s <= {args.max_duration}s")
        else:
            _print_fail("max_duration", f"total={total:.1f}s > {args.max_duration}s")
            max_ok = False

    alt_exists = alt_path.exists()
    n_alt = 0
    if alt_exists:
        try:
            with open(alt_path, "r", encoding="utf-8") as f:
                n_alt = len(json.load(f))
        except Exception:
            n_alt = 0
    info["alternative_entries"] = n_alt
    if alt_exists and n_alt > 0:
        _print_pass("alternative.json", f"{n_alt} entries")
    else:
        _print_fail("alternative.json", f"missing or empty (entries={n_alt})")

    return timeline_path.exists() and alt_exists and n_alt > 0 and max_ok and n_matches > 0, outputs, info


def step_render(args, project_id: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Step 5 - run RenderStage."""
    outputs: List[str] = []
    info: Dict[str, Any] = {}

    stage = RenderStage(project_root=REPO_ROOT, ffmpeg_path=args.ffmpeg)
    result = stage.run(project_id)
    out_path = stage.save_output(project_id, result)
    outputs.append(str(out_path))

    video = Path(result.get("output_file", ""))
    info["output_video"] = str(video)
    info["segments_processed"] = result.get("segments_processed", 0)

    if video.exists() and video.stat().st_size > 0:
        size_mb = _file_size_mb(video)
        # Best-effort duration via ffprobe
        dur_str = "?"
        if shutil.which("ffprobe"):
            rc, out, err = _run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
                timeout=30,
            )
            if rc == 0 and out.strip():
                dur_str = f"{out.strip()}s"
        _print_pass("render", f"{size_mb:.2f} MB, duration~{dur_str}")
        print(f"  Output: {video}")
        return True, outputs, info
    else:
        _print_fail("render", f"output missing or empty: {video}")
        return False, outputs, info


# ────────────────────────────────────────────────────────────────────────────
# Main
# ────────────────────────────────────────────────────────────────────────────

STEPS = [
    (0, "Pre-flight", step_preflight),
    (1, "Transcribe (Whisper)", step_transcribe),
    (2, "Ingest", step_ingest),
    (3, "Index (embeddings)", step_index),
    (4, "Search + Timeline", step_search_timeline),
    (5, "Render", step_render),
]


def main():
    parser = argparse.ArgumentParser(description="GPU demo harness")
    parser.add_argument("--project-id", default="demo_gpu", help="Project ID (default: demo_gpu)")
    parser.add_argument("--language", default="fa", help="Transcription language (default: fa; use 'auto' to auto-detect)")
    parser.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto",
                        help="Device for index/search/transcribe (default: auto)")
    parser.add_argument("--whisper-model", default="base", help="faster-whisper model size (default: base)")
    parser.add_argument("--embedding-model", default="sentence-transformers/all-MiniLM-L6-v2",
                        help="Embedding model name")
    parser.add_argument("--ffmpeg", help="Path to ffmpeg executable (default: PATH)")
    parser.add_argument("--ffprobe", help="Path to ffprobe (default: PATH)")
    parser.add_argument("--srt-offset", type=float, default=1.0,
                        help="Seconds to shift movie.srt times before indexing (default: 1.0; 0 to disable)")
    parser.add_argument("--max-duration", type=float, default=180.0,
                        help="Expected max duration for timeline check (default: 180)")
    parser.add_argument("--skip-preflight", action="store_true", help="Skip step 0 (pre-flight)")
    parser.add_argument("--only", type=int, choices=[0, 1, 2, 3, 4, 5],
                        help="Run only a single step (for re-running after a fix)")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = parser.parse_args()

    setup_logging(level=getattr(__import__("logging"), args.log_level))

    print()
    print(" filmer GPU demo harness")
    print(f"   project-id   : {args.project_id}")
    print(f"   language     : {args.language}")
    print(f"   device       : {args.device}")
    print(f"   whisper model: {args.whisper_model}")
    print(f"   srt-offset   : {args.srt_offset}s")
    print(f"   max-duration : {args.max_duration}s")
    print()

    results = []
    selected = STEPS
    if args.only is not None:
        selected = [s for s in STEPS if s[0] == args.only]
        if not selected:
            print(f"ERROR: no step with number {args.only}")
            sys.exit(1)
    if args.skip_preflight:
        selected = [s for s in selected if s[0] != 0]

    for n, title, fn in selected:
        _print_header(n, title)
        t0 = time.time()
        try:
            passed, outputs, info = fn(args, args.project_id)
        except Exception as e:
            passed, outputs, info = False, [], {"error": str(e)}
            _print_fail("exception", str(e))
        elapsed = time.time() - t0
        results.append({
            "step": n,
            "title": title,
            "passed": passed,
            "elapsed": elapsed,
            "outputs": outputs,
            "info": info,
        })
        print(f"  Elapsed: {elapsed:.2f}s  ->  {'PASS' if passed else 'FAIL'}")

        if not passed and args.only is None:
            print("\n" + "=" * 72)
            print(f" STOPPING: step {n} ({title}) failed.")
            print(" Use --only <n> to re-run just this step after fixing the issue.")
            print("=" * 72)
            break

    # Summary table
    print()
    print("=" * 72)
    print(" SUMMARY")
    print("=" * 72)
    header = f" {'step':>4}  {'title':<26}  {'elapsed':>8}  {'status':<6}  outputs"
    print(header)
    print("-" * len(header))
    for r in results:
        out = r["outputs"][0] if r["outputs"] else "-"
        status = "PASS" if r["passed"] else "FAIL"
        print(f" {r['step']:>4}  {r['title']:<26}  {r['elapsed']:>7.2f}s  {status:<6}  {out}")
    print("=" * 72)

    all_passed = all(r["passed"] for r in results)
    print(f"\nOverall: {'PASS' if all_passed else 'FAIL'}")
    sys.exit(0 if all_passed else 1)


if __name__ == "__main__":
    main()
