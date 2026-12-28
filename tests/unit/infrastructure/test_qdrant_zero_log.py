"""TDD: Zero-Log for Qdrant storage location diagnostics (no filesystem paths or URLs)."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.infrastructure.adapters import qdrant_adapter as module
from src.infrastructure.config.settings import Settings


def test_qdrant_local_and_remote_logs_never_expose_paths_or_urls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_dir = tmp_path / "private_corpus_SECRET_9941"
    secret_dir.mkdir()
    monkeypatch.setattr(module, "SentenceTransformerEmbeddingAdapter", lambda settings: object())
    monkeypatch.setitem(
        __import__("sys").modules,
        "fastembed",
        SimpleNamespace(SparseTextEmbedding=lambda **kw: None),
    )

    class _Client:
        def __init__(self, **kw: object) -> None:
            self.kw = kw

        def get_collections(self) -> None:
            return None

    monkeypatch.setattr(module, "QdrantClient", _Client)
    settings = Settings(qdrant_url=str(secret_dir), qdrant_default_local_path=str(secret_dir))
    with caplog.at_level(logging.INFO):
        module.QdrantAdapter(settings)
    assert str(secret_dir) not in caplog.text
    assert "SECRET_9941" not in caplog.text

    caplog.clear()
    remote = "http://private-host-7742.internal:6333"
    settings_remote = Settings(qdrant_url=remote)
    with caplog.at_level(logging.INFO):
        module.QdrantAdapter(settings_remote)
    assert remote not in caplog.text
    assert "private-host-7742" not in caplog.text
