"""Final-video delivery route (scenario 5: hand the output to the frontend).

  GET /api/outputs/{filename}   stream/download a rendered final video.

The filename is matched against every project's ``outputs/`` directory.
Path traversal is rejected up front; only files that actually exist in an
``outputs/`` folder are served.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from api.jobs import pipeline_jobs as pj
from api.routes.projects import VIDEO_EXTS

router = APIRouter(prefix="/api/outputs", tags=["delivery"])


@router.get("/{filename}")
def deliver_output(filename: str) -> FileResponse:
    """Stream a rendered output video by filename (searched across projects)."""
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or filename.startswith(".")
        or ".." in filename
    ):
        raise HTTPException(status_code=400, detail="invalid filename")
    ext = Path(filename).suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported output extension '{ext}' (allowed: {sorted(VIDEO_EXTS)})",
        )

    root = pj.projects_root()
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            cand = d / "outputs" / filename
            if cand.is_file():
                return FileResponse(
                    path=str(cand),
                    filename=filename,
                    media_type="video/mp4" if ext == ".mp4" else "video/*",
                )
    raise HTTPException(status_code=404, detail=f"output not found: {filename}")
