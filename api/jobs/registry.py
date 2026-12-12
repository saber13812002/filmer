"""Async job registry for the Filmer web service.

Jobs are:
  * created via the API (``POST /api/projects/{id}/jobs`` or the dedicated
    upload endpoints that auto-queue a job),
  * executed by an in-process thread pool (one job at a time by default),
  * retried automatically on failure (``max_retries`` with exponential
    backoff),
  * persisted to ``<projects_root>/<project>/jobs.json`` so status and logs
    survive process restarts and are verifiable on disk,
  * queried via ``GET /api/jobs/{id}`` / ``GET /api/jobs/{id}/logs`` /
    ``POST /api/jobs/{id}/retry``.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

LogFn = Callable[[str], None]
JobFn = Callable[[str, Dict[str, Any], "Job", LogFn], Any]

MAX_LOG_LINES = 500


@dataclass
class Job:
    id: str
    project_id: str
    type: str
    params: Dict[str, Any]
    status: str = "pending"          # pending | running | succeeded | failed
    attempts: int = 0
    max_retries: int = 3
    retry_backoff_sec: float = 10.0
    created_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    result: Optional[Any] = None
    error: Optional[str] = None
    last_error: Optional[str] = None
    logs: List[Dict[str, str]] = field(default_factory=list)

    def add_log(self, msg: str, level: str = "info") -> None:
        self.logs.append({
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "msg": str(msg),
        })
        if len(self.logs) > MAX_LOG_LINES:
            self.logs = self.logs[-MAX_LOG_LINES:]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "project_id": self.project_id, "type": self.type,
            "params": self.params, "status": self.status,
            "attempts": self.attempts, "max_retries": self.max_retries,
            "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "result": self.result,
            "error": self.error, "last_error": self.last_error,
            "logs": self.logs[-20:],  # tail in listings; full logs via /logs
        }


class JobRegistry:
    """Thread-safe in-memory job store with on-disk persistence."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: Dict[str, Job] = {}
        self._executor: Optional[ThreadPoolExecutor] = None

    # ── persistence ─────────────────────────────────────────────────────

    @staticmethod
    def _jobs_path(projects_root: str, project_id: str) -> Path:
        return Path(projects_root) / project_id / "jobs.json"

    def _persist(self, projects_root: str, project_id: str) -> None:
        path = self._jobs_path(projects_root, project_id)
        with self._lock:
            jobs = [j.to_dict() for j in self._jobs.values()
                    if j.project_id == project_id]
        payload = json.dumps(jobs, ensure_ascii=False, indent=1)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".jobs.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, path)
        except OSError:
            pass  # persistence is best-effort; in-memory state is authoritative

    def load_project(self, projects_root: str, project_id: str) -> None:
        """Restore persisted jobs (e.g. after a restart).

        Jobs that were ``running``/``pending`` at shutdown are marked failed
        with a clear error so the client can call /retry.
        """
        path = self._jobs_path(projects_root, project_id)
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        with self._lock:
            for item in data:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                if item.get("status") in ("running", "pending") and item.get("id") not in self._jobs:
                    item["status"] = "failed"
                    item["error"] = item.get("error") or "interrupted by server restart"
                    item["last_error"] = "interrupted by server restart"
                job = Job(
                    id=item["id"], project_id=item.get("project_id", project_id),
                    type=item.get("type", ""), params=item.get("params", {}),
                    status=item.get("status", "pending"),
                    attempts=item.get("attempts", 0),
                    max_retries=item.get("max_retries", 3),
                    retry_backoff_sec=item.get("retry_backoff_sec", 10.0),
                    created_at=item.get("created_at", ""),
                    started_at=item.get("started_at"),
                    finished_at=item.get("finished_at"),
                    result=item.get("result"), error=item.get("error"),
                    last_error=item.get("last_error"),
                    logs=item.get("logs", [])[-MAX_LOG_LINES:],
                )
                self._jobs[job.id] = job

    # ── creation / query ────────────────────────────────────────────────

    def create(self, *, project_id: str, type: str, params: Dict[str, Any],
               max_retries: int = 3, retry_backoff_sec: float = 10.0,
               projects_root: str = "/app/projects") -> Job:
        job = Job(
            id=f"job_{uuid.uuid4().hex[:10]}",
            project_id=project_id, type=type, params=params or {},
            max_retries=max(1, int(max_retries)),
            retry_backoff_sec=max(0.0, float(retry_backoff_sec)),
        )
        with self._lock:
            self._jobs[job.id] = job
        self._persist(projects_root, project_id)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list_for_project(self, project_id: str) -> List[Job]:
        with self._lock:
            jobs = [j for j in self._jobs.values() if j.project_id == project_id]
        return sorted(jobs, key=lambda j: j.created_at, reverse=True)

    def has_active(self, project_id: str) -> bool:
        return any(j.status in ("pending", "running")
                   for j in self.list_for_project(project_id))

    def load_all_projects(self, projects_root: str) -> None:
        """Restore persisted jobs from every project under ``projects_root``."""
        root = Path(projects_root)
        if not root.is_dir():
            return
        for d in sorted(root.iterdir()):
            if d.is_dir() and (d / "jobs.json").exists():
                self.load_project(projects_root, d.name)

    def find_job(self, job_id: str, projects_root: str) -> Optional[Job]:
        """Look up a job by id, restoring persisted state if needed.

        In-memory state wins; otherwise every project's ``jobs.json`` is
        scanned (so status works after a server restart without the client
        knowing which project a job belongs to).
        """
        job = self.get(job_id)
        if job is not None:
            return job
        self.load_all_projects(projects_root)
        return self.get(job_id)

    def reset_for_retry(self, job_id: str) -> Optional[Job]:
        """Re-queue a finished job (attempts reset to 0)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.status in ("pending", "running"):
                return job
            job.status = "pending"
            job.attempts = 0
            job.error = None
            job.started_at = None
            job.finished_at = None
            job.add_log("job re-queued via retry (attempts reset)", level="info")
            return job

    # ── execution ───────────────────────────────────────────────────────

    def _executor_for(self, workers: int = 1) -> ThreadPoolExecutor:
        with self._lock:
            if self._executor is None or self._executor._max_workers != max(1, workers):
                if self._executor is not None:
                    self._executor.shutdown(wait=False)
                self._executor = ThreadPoolExecutor(max_workers=max(1, workers))
            return self._executor

    def submit(self, job: Job, func: JobFn, projects_root: str) -> None:
        self._executor_for().submit(self._run, job, func, projects_root)

    def _run(self, job: Job, func: JobFn, projects_root: str) -> None:
        while True:
            job.attempts += 1
            job.status = "running"
            job.started_at = time.strftime("%Y-%m-%d %H:%M:%S")
            job.add_log(f"attempt {job.attempts}/{job.max_retries} started", level="info")
            self._persist(projects_root, job.project_id)

            def log_fn(msg: str, level: str = "info") -> None:
                job.add_log(msg, level=level)

            try:
                result = func(job.project_id, job.params, job, log_fn)
                job.status = "succeeded"
                job.result = result
                job.error = None
                job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
                job.add_log(f"attempt {job.attempts} succeeded", level="info")
                break
            except Exception as e:  # noqa: BLE001 — recorded + retried
                job.last_error = f"{type(e).__name__}: {e}"
                job.add_log(f"attempt {job.attempts} failed: {job.last_error}", level="error")
                job.add_log(traceback.format_exc()[-800:], level="error")
                if job.attempts >= job.max_retries:
                    job.status = "failed"
                    job.error = job.last_error
                    job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
                    job.add_log(f"job failed after {job.attempts} attempts", level="error")
                else:
                    wait = job.retry_backoff_sec * (2 ** (job.attempts - 1))
                    job.status = "pending"
                    job.add_log(f"retrying in {wait:.0f}s", level="warn")
                self._persist(projects_root, job.project_id)
                if job.status == "failed":
                    break
                time.sleep(wait)
            self._persist(projects_root, job.project_id)


# Module-level singleton (the web app uses one registry).
registry = JobRegistry()
