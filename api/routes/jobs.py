"""Async job lifecycle routes (scenario 4: request → poll → retry → error log).

  POST /api/projects/{id}/jobs       create + submit a job of any known type
  GET  /api/projects/{id}/jobs       list a project's jobs (tail logs inline)
  GET  /api/jobs/{job_id}            poll one job's status/result
  GET  /api/jobs/{job_id}/logs       full error/progress log history
  POST /api/jobs/{job_id}/retry      re-queue a failed (or finished) job

Jobs are executed by the in-process registry (one at a time per registry)
with automatic retries (exponential backoff) and on-disk persistence in
``<projects_root>/<project>/jobs.json`` — so status survives restarts and
every claim is verifiable on disk.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from api.jobs import pipeline_jobs as pj
from api.jobs.registry import registry
from api.models import (
    JobBatchCreate,
    JobBatchResponse,
    JobCreate,
    JobListResponse,
    JobLogsResponse,
    JobStatus,
)
from api.routes.projects import require_project

router = APIRouter(tags=["jobs"])


@router.post("/api/projects/{project_id}/jobs", response_model=JobStatus, status_code=202)
def create_job(project_id: str, payload: JobCreate) -> JobStatus:
    """Create and submit an async job. Returns immediately (202)."""
    require_project(project_id)
    if payload.type not in pj.JOB_FUNCS:
        raise HTTPException(
            status_code=422,
            detail=f"unknown job type '{payload.type}'. "
                   f"Available: {sorted(pj.JOB_FUNCS)}",
        )
    job = registry.create(
        project_id=project_id,
        type=payload.type,
        params=payload.params or {},
        max_retries=payload.max_retries,
        retry_backoff_sec=payload.retry_backoff_sec,
        projects_root=str(pj.projects_root()),
    )
    registry.submit(job, pj.JOB_FUNCS[payload.type], str(pj.projects_root()))
    return JobStatus.from_job(job)


@router.post(
    "/api/projects/{project_id}/jobs/batch",
    response_model=JobBatchResponse, status_code=202,
)
def create_job_batch(project_id: str, payload: JobBatchCreate) -> JobBatchResponse:
    """Submit several jobs in one request (e.g. all 4 narration x collection
    combos of one project).  Jobs are submitted in order; the single-worker
    job pool executes them serially.  An unknown type in the batch is a 422
    before any job of the batch is submitted."""
    require_project(project_id)
    for item in payload.jobs:
        if item.type not in pj.JOB_FUNCS:
            raise HTTPException(
                status_code=422,
                detail=f"unknown job type '{item.type}'. "
                       f"Available: {sorted(pj.JOB_FUNCS)}",
            )
    created = []
    for item in payload.jobs:
        job = registry.create(
            project_id=project_id,
            type=item.type,
            params=item.params or {},
            max_retries=item.max_retries,
            retry_backoff_sec=item.retry_backoff_sec,
            projects_root=str(pj.projects_root()),
        )
        registry.submit(job, pj.JOB_FUNCS[item.type], str(pj.projects_root()))
        created.append(JobStatus.from_job(job))
    return JobBatchResponse(
        project_id=project_id,
        job_ids=[c.id for c in created],
        jobs=created,
    )


@router.get("/api/projects/{project_id}/jobs", response_model=JobListResponse)
def list_project_jobs(project_id: str) -> JobListResponse:
    require_project(project_id)
    registry.load_project(str(pj.projects_root()), project_id)
    jobs = registry.list_for_project(project_id)
    return JobListResponse(jobs=[JobStatus.from_job(j) for j in jobs])


@router.get("/api/jobs/{job_id}", response_model=JobStatus)
def get_job(job_id: str) -> JobStatus:
    job = registry.find_job(job_id, str(pj.projects_root()))
    if job is None:
        raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
    return JobStatus.from_job(job)


@router.get("/api/jobs/{job_id}/logs", response_model=JobLogsResponse)
def get_job_logs(job_id: str) -> JobLogsResponse:
    job = registry.find_job(job_id, str(pj.projects_root()))
    if job is None:
        raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
    return JobLogsResponse(id=job.id, status=job.status, error=job.error,
                           logs=list(job.logs))


@router.post("/api/jobs/{job_id}/retry", response_model=JobStatus)
def retry_job(job_id: str) -> JobStatus:
    """Re-queue a finished job (attempts reset). 409 while it is still active."""
    job = registry.find_job(job_id, str(pj.projects_root()))
    if job is None:
        raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
    if job.status in ("pending", "running"):
        raise HTTPException(
            status_code=409, detail=f"job is already {job.status} — nothing to retry")
    if job.type not in pj.JOB_FUNCS:
        raise HTTPException(
            status_code=422,
            detail=f"job type '{job.type}' has no implementation to re-run",
        )
    registry.reset_for_retry(job_id)
    registry.submit(job, pj.JOB_FUNCS[job.type], str(pj.projects_root()))
    return JobStatus.from_job(job)
