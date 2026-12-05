"""Pytest configuration for the ``filmer`` test suite.

Two responsibilities:

1. Ensure the repository root is on ``sys.path`` so ``import src...`` works
   regardless of how pytest is invoked (``pytest tests/`` from the repo root,
   or from within ``tests/``).
2. Provide a per-test **temporary project directory** fixture that mirrors the
   ``projects/<id>/{data,outputs,configs,logs,index/chroma,index/embeddings_cache}``
   layout the stages expect. This keeps every test fully offline and isolated.

The suite is deterministic and offline: no network, no live vector-DB, and no
real ASR. Anything that would touch the network or a real DB is mocked.
"""

import sys
from pathlib import Path

import pytest

# ── sys.path: make `src.*` importable ────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture
def repo_root() -> Path:
    """The repository root (parent of this ``tests/`` directory)."""
    return REPO_ROOT


@pytest.fixture
def temp_project(tmp_path: Path) -> Path:
    """A temporary, fully-structured project workspace.

    Creates ``tmp_path/projects/<id>/{data,outputs,configs,logs,index/chroma,
    index/embeddings_cache}`` and returns the ``projects/<id>`` path. The caller
    passes ``tmp_path`` as ``project_root`` to any ``BaseStage`` so that
    ``stage.get_project_path(project_id)`` resolves inside the temp tree.
    """
    project_id = "test_project"
    base = tmp_path / "projects" / project_id
    for sub in (
        "data",
        "outputs",
        "configs",
        "logs",
        "index/chroma",
        "index/embeddings_cache",
    ):
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


@pytest.fixture
def chroma_persist_dir(tmp_path: Path) -> Path:
    """A dedicated persistence directory for ChromaDB in the temp tree."""
    d = tmp_path / "chroma_persist"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def test_data_dir(repo_root: Path) -> Path:
    """The repository's synthetic ``test_data/`` directory (if present)."""
    return repo_root / "test_data"
