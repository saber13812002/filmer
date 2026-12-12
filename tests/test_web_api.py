"""End-to-end tests for the new web API (projects / uploads / jobs / delivery).

Fully offline and deterministic:
  * the 0→100% pipeline functions are monkeypatched with deterministic fakes
    (no ASR, no embeddings, no Qdrant, no ffmpeg);
  * all project I/O happens in a per-test tmp projects root
    (``api.jobs.pipeline_jobs.projects_root`` is monkeypatched);
  * the settings round-trip test uses a tmp settings file
    (``api.app.SETTINGS_CONFIG_PATH`` is monkeypatched), so the real
    ``config/settings.json`` is never touched.

Covers the user scenarios:
  1. project create (movie + language),
  2. movie SRT upload + generation job,
  3. one-by-one narration upload with auto-queued transcription,
  4. async job: create → poll → logs → retry (auto-retry on failure included),
  5. files/outputs listing + final-video delivery endpoint,
     settings round-trip (max_scene_repeats + 3–7 s segment duration mode).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import app
# NOTE: `import api.app as x` returns the *FastAPI instance* here because
# api/__init__.py binds `from .app import app` at package level, shadowing
# the submodule name. Use importlib to get the actual module object.
import importlib as _importlib
app_module = _importlib.import_module("api.app")
from api.jobs import pipeline_jobs as pj
from api.jobs import registry as registry_mod


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Isolated TestClient: tmp projects root + clean registry per test."""
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setattr(pj, "projects_root", lambda: root)
    before = set(registry_mod.registry._jobs.keys())
    with TestClient(app) as c:
        yield c
    registry_mod.registry._jobs = {
        k: v for k, v in registry_mod.registry._jobs.items() if k in before
    }


def _wait_status(client, job_id: str, wanted, timeout: float = 20.0) -> dict:
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        r = client.get(f"/api/jobs/{job_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in wanted:
            return last
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} never reached {wanted}; last={last}")


def _make_project(client, name="Chef Demo", language="en") -> str:
    r = client.post("/api/projects", json={"name": name, "language": language})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 1+2+3: project → movie → srt → narration (auto-transcribe)
# ──────────────────────────────────────────────────────────────────────────────

def test_project_lifecycle_movie_srt_narration(client, monkeypatch):
    pid = _make_project(client)

    # movie upload
    r = client.post(
        f"/api/projects/{pid}/movie",
        files={"file": ("movie.mp4", b"FAKEMOVIEBYTES", "video/mp4")},
        data={"language": "en"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "movie" and body["language"] == "en"
    assert Path(body["file"]).exists()

    # unsupported extension rejected
    r = client.post(
        f"/api/projects/{pid}/movie",
        files={"file": ("movie.txt", b"x", "text/plain")},
    )
    assert r.status_code == 422

    # srt upload
    srt_body = "1\n00:00:00,000 --> 00:00:04,000\ntest line\n"
    r = client.post(
        f"/api/projects/{pid}/srt",
        files={"file": ("movie.srt", srt_body.encode(), "application/x-subrip")},
    )
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "srt"

    # generate-srt job requires a movie: with a fake job func it succeeds
    monkeypatch.setitem(pj.JOB_FUNCS, "generate_movie_srt",
                        lambda p, params, job, log: {"srt": "x", "entries": 1})
    r = client.post(f"/api/projects/{pid}/srt/generate")
    assert r.status_code == 202, r.text
    gen_job = r.json()
    info = _wait_status(client, gen_job["id"], {"succeeded"})
    assert info["type"] == "generate_movie_srt"

    # narration upload auto-queues a transcription job (fake ASR writes the SRT)
    def fake_transcribe(project_id, params, job, log):
        audio = pj.project_dir(project_id) / "narrations" / params["narration_id"]
        out = audio.with_suffix(".srt")
        out.write_text(srt_body, encoding="utf-8")
        return {"narration_id": params["narration_id"], "srt": str(out),
                "entries": 1, "service": "fake", "reported_language": "en",
                "script": "EN-LATIN"}

    monkeypatch.setitem(pj.JOB_FUNCS, "transcribe_narration", fake_transcribe)
    r = client.post(
        f"/api/projects/{pid}/narrations",
        files={"file": ("narr1.m4a", b"FAKEAUDIO", "audio/mp4")},
        data={"narration_id": "narr1", "language": "en"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "narration"
    assert body["job"]["type"] == "transcribe_narration"
    info = _wait_status(client, body["job"]["id"], {"succeeded"})
    assert info["result"]["entries"] == 1
    assert (pj.project_dir(pid) / "narrations" / "narr1.srt").exists()

    # project view shows movie + narration with has_srt
    r = client.get(f"/api/projects/{pid}")
    assert r.status_code == 200
    pbody = r.json()
    assert pbody["movie"] == "movie.mp4"
    assert pbody["srt"] == "movie.srt"
    assert pbody["narrations"][0]["id"] == "narr1"
    assert pbody["narrations"][0]["has_srt"] is True

    # files listing
    r = client.get(f"/api/projects/{pid}/files")
    assert r.status_code == 200
    names = {f["name"] for f in r.json()["files"]}
    assert {"movie.mp4", "movie.srt", "narrations/narr1.m4a",
            "narrations/narr1.srt", "project.json", "jobs.json"} <= names

    # projects list
    r = client.get("/api/projects")
    assert r.status_code == 200
    assert any(p["id"] == pid for p in r.json()["projects"])


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 4: async job lifecycle (poll, logs, retry, auto-retry, persistence)
# ──────────────────────────────────────────────────────────────────────────────

def test_async_job_auto_retry_then_success(client, monkeypatch):
    pid = _make_project(client)
    calls = {"n": 0}

    def flaky(project_id, params, job, log):
        calls["n"] += 1
        log(f"flaky call {calls['n']}")
        if calls["n"] < 2:
            raise RuntimeError("boom (simulated)")
        return {"ok": True, "calls": calls["n"]}

    monkeypatch.setitem(pj.JOB_FUNCS, "render", flaky)
    r = client.post(
        f"/api/projects/{pid}/jobs",
        json={"type": "render", "params": {"timeline_file": "x.json"},
              "max_retries": 3, "retry_backoff_sec": 0.0},
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]
    info = _wait_status(client, job_id, {"succeeded"})
    assert info["attempts"] == 2          # failed once, auto-retried once
    assert calls["n"] == 2
    assert info["result"]["ok"] is True

    # error log kept for the failed attempt
    r = client.get(f"/api/jobs/{job_id}/logs")
    assert r.status_code == 200
    logs = r.json()["logs"]
    assert any("boom (simulated)" in l["msg"] and l["level"] == "error" for l in logs)

    # manual retry of a finished job re-runs it
    r = client.post(f"/api/jobs/{job_id}/retry")
    assert r.status_code == 200, r.text
    info = _wait_status(client, job_id, {"succeeded"})
    assert calls["n"] == 3 and info["attempts"] == 1

    # retry of an active job → 409
    # deterministic: the job blocks on a gate until we test retry-while-active
    gate = threading.Event()

    def gated(project_id, params, job, log):
        gate.wait(timeout=10.0)
        return {"ok": True}

    monkeypatch.setitem(pj.JOB_FUNCS, "render", gated)
    r2 = client.post(
        f"/api/projects/{pid}/jobs",
        json={"type": "render", "params": {}, "retry_backoff_sec": 0.0},
    )
    active = r2.json()
    status = ""
    deadline = time.time() + 10.0
    while time.time() < deadline:
        status = client.get(f"/api/jobs/{active['id']}").json()["status"]
        if status == "running":
            break
        time.sleep(0.02)
    assert status == "running"
    assert client.post(f"/api/jobs/{active['id']}/retry").status_code == 409
    gate.set()
    _wait_status(client, active["id"], {"succeeded"})


def test_job_failure_is_persisted_with_error_log(client, monkeypatch, tmp_path):
    pid = _make_project(client)

    def always_fail(project_id, params, job, log):
        log("about to fail", level="info")
        raise ValueError("hard failure (simulated)")

    monkeypatch.setitem(pj.JOB_FUNCS, "index_movie", always_fail)
    r = client.post(
        f"/api/projects/{pid}/jobs",
        json={"type": "index_movie", "params": {},
              "max_retries": 2, "retry_backoff_sec": 0.0},
    )
    assert r.status_code == 202
    job_id = r.json()["id"]
    info = _wait_status(client, job_id, {"failed"})
    assert info["status"] == "failed"
    assert "hard failure" in (info["error"] or "")
    assert info["attempts"] == info["max_retries"] == 2

    # jobs.json persisted on disk with the final state (verifiable)
    jobs_json = pj.project_dir(pid) / "jobs.json"
    assert jobs_json.exists()
    import json as _json
    persisted = _json.loads(jobs_json.read_text(encoding="utf-8"))
    match = [j for j in persisted if j["id"] == job_id]
    assert match and match[0]["status"] == "failed"
    assert any("hard failure" in l["msg"] for l in match[0]["logs"])

    # unknown job type → 422; unknown job → 404; missing project → 404
    assert client.post(f"/api/projects/{pid}/jobs",
                       json={"type": "nope"}).status_code == 422
    assert client.get("/api/jobs/does_not_exist").status_code == 404
    assert client.post("/api/projects/ghost/jobs",
                       json={"type": "render"}).status_code == 404


def test_project_jobs_listing(client, monkeypatch):
    pid = _make_project(client)
    monkeypatch.setitem(pj.JOB_FUNCS, "search_narration",
                        lambda p, params, job, log: {"matches": 0})
    r = client.post(f"/api/projects/{pid}/jobs",
                    json={"type": "search_narration", "params": {}})
    assert r.status_code == 202
    job_id = r.json()["id"]
    _wait_status(client, job_id, {"succeeded"})
    r = client.get(f"/api/projects/{pid}/jobs")
    assert r.status_code == 200
    assert [j["id"] for j in r.json()["jobs"]] == [job_id]


# ──────────────────────────────────────────────────────────────────────────────
# Scenario 5: settings round-trip + output delivery
# ──────────────────────────────────────────────────────────────────────────────

def test_settings_roundtrip_scene_repeats_and_duration_mode(client, tmp_path, monkeypatch):
    tmp_settings = tmp_path / "settings_test.json"
    monkeypatch.setattr(app_module, "SETTINGS_CONFIG_PATH", tmp_settings)

    r = client.post("/api/config/settings", json={
        "max_scene_repeats": 3,
        "segment_duration_mode": "random",
        "segment_duration_fixed": 5.0,
        "segment_duration_seed": 42,
        "max_duration": 0.0,          # 0 → unlimited (full podcast)
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["max_scene_repeats"] == 3
    assert body["segment_duration_mode"] == "random"
    assert body["segment_duration_fixed"] == 5.0
    assert body["segment_duration_seed"] == 42
    assert body["max_duration"] is None

    r = client.get("/api/config/settings")
    assert r.status_code == 200
    assert r.json()["max_scene_repeats"] == 3
    assert r.json()["segment_duration_mode"] == "random"

    # invalid mode rejected to null
    r = client.post("/api/config/settings", json={"segment_duration_mode": "bogus"})
    assert r.status_code == 200
    assert r.json()["segment_duration_mode"] is None

    # restore defaults on the tmp file
    r = client.post("/api/config/settings", json={
        "max_scene_repeats": 2, "segment_duration_mode": None, "max_duration": 180.0,
    })
    assert r.json()["max_scene_repeats"] == 2
    assert r.json()["max_duration"] == 180.0
    assert client.get("/api/config/settings").json()["segment_duration_mode"] is None


def test_output_delivery_and_traversal_guard(client, monkeypatch):
    pid = _make_project(client)
    outdir = pj.project_dir(pid) / "outputs"
    outdir.mkdir(exist_ok=True)
    vid = outdir / "final_x.mp4"
    vid.write_bytes(b"FAKEVIDEOBYTES")

    r = client.get("/api/outputs/final_x.mp4")
    assert r.status_code == 200
    assert r.content == b"FAKEVIDEOBYTES"
    assert "video" in (r.headers.get("content-type") or "")

    # missing file → 404
    assert client.get("/api/outputs/missing.mp4").status_code == 404
    # traversal → 400
    assert client.get("/api/outputs/..%2F..%2Fsecret").status_code in (400, 404)
    # non-video extension → 400
    assert client.get("/api/outputs/jobs.json").status_code == 400


def test_outputs_listing(client, monkeypatch):
    pid = _make_project(client)
    outdir = pj.project_dir(pid) / "outputs"
    outdir.mkdir(exist_ok=True)
    (outdir / "a.mp4").write_bytes(b"0" * 2048)
    r = client.get(f"/api/projects/{pid}/outputs")
    assert r.status_code == 200
    outputs = r.json()["outputs"]
    assert len(outputs) == 1
    assert outputs[0]["name"] == "a.mp4"
    assert outputs[0]["size_mb"] == round(2048 / 1048576, 2)
    # duration is best-effort (ffprobe fails on fake bytes) → null
    assert outputs[0]["duration_s"] is None


# ---------------------------------------------------------------------------
# Scenario 5 (Part-2 gap-fillers): per-project settings + batch job submit
# ---------------------------------------------------------------------------

def test_per_project_settings_override_effective_and_job_wiring(
        client, tmp_path, monkeypatch):
    # deterministic global settings (tmp file, never the real config)
    tmp_settings = tmp_path / "settings_test.json"
    monkeypatch.setattr(app_module, "SETTINGS_CONFIG_PATH", tmp_settings)
    assert client.get("/api/config/settings").status_code == 200

    pid = _make_project(client)
    # unknown project -> 404
    assert client.get("/api/projects/no_such_proj/settings").status_code == 404

    # GET before any override: empty overrides, effective == global
    r = client.get(f"/api/projects/{pid}/settings")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["project_id"] == pid
    assert body["overrides"] == {}
    assert body["effective"]["max_scene_repeats"] == 2  # DEFAULT_SETTINGS

    # POST overrides (max_scene_repeats + 3-7s random mode + seed)
    r = client.post(f"/api/projects/{pid}/settings", json={
        "max_scene_repeats": 5,
        "segment_duration_mode": "random",
        "segment_duration_seed": 7,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["overrides"] == {
        "max_scene_repeats": 5, "segment_duration_mode": "random",
        "segment_duration_seed": 7,
    }
    assert body["effective"]["max_scene_repeats"] == 5
    assert body["effective"]["segment_duration_mode"] == "random"
    assert body["effective"]["segment_duration_seed"] == 7

    # verifiable on disk: per-project settings.json next to project.json
    sfile = pj.project_dir(pid) / "settings.json"
    assert sfile.exists()
    import json as _json
    ondisk = _json.loads(sfile.read_text(encoding="utf-8"))
    assert ondisk["max_scene_repeats"] == 5
    assert ondisk["segment_duration_mode"] == "random"

    # GET round-trip
    r = client.get(f"/api/projects/{pid}/settings")
    assert r.json()["overrides"]["segment_duration_seed"] == 7

    # the job layer must see the per-project overrides (wiring check):
    # a fake build_timeline reports the TimelineOptions it actually received
    def fake_build_timeline(project_id, params, job, log):
        opts = pj._timeline_options(project_id, params)
        eff = pj._effective_settings(project_id)
        return {"opts_cap": opts.max_scene_repeats,
                "opts_mode": opts.segment_duration_mode,
                "opts_seed": opts.segment_duration_seed,
                "eff_cap": eff.get("max_scene_repeats")}
    monkeypatch.setitem(pj.JOB_FUNCS, "build_timeline", fake_build_timeline)
    r = client.post(f"/api/projects/{pid}/jobs",
                    json={"type": "build_timeline", "params": {}})
    assert r.status_code == 202, r.text
    info = _wait_status(client, r.json()["id"], {"succeeded"})
    assert info["result"]["opts_cap"] == 5
    assert info["result"]["opts_mode"] == "random"
    assert info["result"]["opts_seed"] == 7
    assert info["result"]["eff_cap"] == 5

    # explicit null removes the override -> back to global
    r = client.post(f"/api/projects/{pid}/settings",
                    json={"max_scene_repeats": None})
    assert r.json()["overrides"] == {
        "segment_duration_mode": "random", "segment_duration_seed": 7,
    }
    global_cap = app_module._load_settings().get("max_scene_repeats")
    assert r.json()["effective"]["max_scene_repeats"] == global_cap

    # invalid mode is normalized away (lenient contract, no 422)
    r = client.post(f"/api/projects/{pid}/settings",
                    json={"segment_duration_mode": "bogus"})
    assert r.status_code == 200
    assert "segment_duration_mode" not in r.json()["overrides"]


def test_batch_jobs_submit_in_order(client, monkeypatch):
    pid = _make_project(client)
    order: list = []

    def make_fake(name):
        def fake(project_id, params, job, log):
            order.append(name)
            if name == "search_narration":
                time.sleep(0.4)  # overlap window: next job already queued
            return {"ok": True, "which": name}
        return fake

    monkeypatch.setitem(pj.JOB_FUNCS, "search_narration",
                        make_fake("search_narration"))
    monkeypatch.setitem(pj.JOB_FUNCS, "build_timeline",
                        make_fake("build_timeline"))
    monkeypatch.setitem(pj.JOB_FUNCS, "render", make_fake("render"))

    r = client.post(f"/api/projects/{pid}/jobs/batch", json={
        "jobs": [
            {"type": "search_narration", "params": {}},
            {"type": "build_timeline", "params": {}},
            {"type": "render", "params": {}},
        ],
    })
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["project_id"] == pid
    assert len(body["job_ids"]) == 3
    assert [j["type"] for j in body["jobs"]] == [
        "search_narration", "build_timeline", "render"]
    for j in body["jobs"]:
        _wait_status(client, j["id"], {"succeeded"})

    # single-worker pool executes the batch serially in submission order
    assert order == ["search_narration", "build_timeline", "render"]

    # empty batch -> 422 (min_length=1)
    r = client.post(f"/api/projects/{pid}/jobs/batch", json={"jobs": []})
    assert r.status_code == 422

    # unknown type in the batch -> 422 and NOTHING is submitted
    before = [j.id for j in registry_mod.registry.list_for_project(pid)]
    r = client.post(f"/api/projects/{pid}/jobs/batch", json={
        "jobs": [{"type": "no_such_job", "params": {}}],
    })
    assert r.status_code == 422
    after = [j.id for j in registry_mod.registry.list_for_project(pid)]
    assert before == after

