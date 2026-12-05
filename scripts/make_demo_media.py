"""Generate synthetic demo media (movie.mp4 + narration.m4a) with ffmpeg.

Creates:
    films/input/movie.mp4          - 600 s, 1280x720, h264 test pattern + sine audio
    films/narration/narration.m4a  - 180 s, aac audio (sine tone)

Usage:
    python scripts/make_demo_media.py [--ffmpeg PATH] [--duration 600]
                                       [--narration-duration 180]
                                       [--root .]

Exits non-zero if ffmpeg is missing or any generation fails.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path


def _run(cmd, timeout=None):
    """Run a command and return (returncode, stdout, stderr)."""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=timeout
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {timeout}s"
    except FileNotFoundError:
        return -1, "", f"executable not found: {cmd[0]}"


def _size_mb(path: Path) -> float:
    try:
        return path.stat().st_size / (1024.0 * 1024.0)
    except OSError:
        return 0.0


def generate_movie(ffmpeg, out_path: Path, duration: int) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=1280x720:rate=25",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac",
        "-shortest",
        "-y",
        str(out_path),
    ]
    rc, out, err = _run(cmd, timeout=600)
    if rc != 0:
        print(f"  ffmpeg stderr (last 500 chars):\n{err[-500:]}")
        return False
    return out_path.exists() and out_path.stat().st_size > 0


def generate_narration(ffmpeg, out_path: Path, duration: int) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-f", "lavfi", "-i", f"sine=frequency=330:duration={duration}",
        "-c:a", "aac",
        "-y",
        str(out_path),
    ]
    rc, out, err = _run(cmd, timeout=120)
    if rc != 0:
        print(f"  ffmpeg stderr (last 500 chars):\n{err[-500:]}")
        return False
    return out_path.exists() and out_path.stat().st_size > 0


def main():
    parser = argparse.ArgumentParser(description="Generate synthetic demo media")
    parser.add_argument("--ffmpeg", help="Path to ffmpeg executable (default: PATH)")
    parser.add_argument("--duration", type=int, default=600,
                        help="Movie duration in seconds (default: 600)")
    parser.add_argument("--narration-duration", type=int, default=180,
                        help="Narration duration in seconds (default: 180)")
    parser.add_argument("--root", type=Path, default=Path("."),
                        help="Repo root (default: current dir)")
    args = parser.parse_args()

    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg:
        print("FAIL: ffmpeg not found on PATH. Install ffmpeg first.")
        print("  Windows:  winget install ffmpeg   (or choco install ffmpeg)")
        print("  macOS:    brew install ffmpeg")
        print("  Linux:    apt install ffmpeg      (or yum/dnf)")
        sys.exit(1)

    print(f"Using ffmpeg: {ffmpeg}")

    movie_path = args.root / "films" / "input" / "movie.mp4"
    narration_path = args.root / "films" / "narration" / "narration.m4a"

    results = []

    print(f"\n[1/2] Generating movie: {movie_path} ({args.duration}s)")
    ok = generate_movie(ffmpeg, movie_path, args.duration)
    size = _size_mb(movie_path) if movie_path.exists() else 0.0
    results.append(("movie.mp4", movie_path, size, ok))
    print(f"  -> {movie_path}  ({size:.2f} MB)  {'PASS' if ok else 'FAIL'}")

    print(f"\n[2/2] Generating narration: {narration_path} ({args.narration_duration}s)")
    ok = generate_narration(ffmpeg, narration_path, args.narration_duration)
    size = _size_mb(narration_path) if narration_path.exists() else 0.0
    results.append(("narration.m4a", narration_path, size, ok))
    print(f"  -> {narration_path}  ({size:.2f} MB)  {'PASS' if ok else 'FAIL'}")

    print("\n" + "=" * 60)
    print("Summary:")
    for name, path, size, ok in results:
        print(f"  {name:20s}  {size:8.2f} MB  {'PASS' if ok else 'FAIL'}")
    print("=" * 60)

    all_ok = all(ok for (_, _, _, ok) in results)
    if all_ok:
        print("All demo media generated successfully.")
        sys.exit(0)
    else:
        print("One or more media files failed to generate.")
        sys.exit(1)


if __name__ == "__main__":
    main()
