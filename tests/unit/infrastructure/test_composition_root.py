"""Unit tests for the composition root wiring."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.infrastructure.composition.root import CompositionRoot


@pytest.fixture
def patched_adapters(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Replace heavy adapters with lightweight fakes before building the graph."""
    from src.infrastructure.composition import root as root_module

    embedding = MagicMock(name="embedding")
    vector_repo = MagicMock(name="vector_repo")
    llm = MagicMock(name="llm")
    extractor = MagicMock(name="extractor")
    stt = MagicMock(name="stt")

    monkeypatch.setattr(
        root_module, "SentenceTransformerEmbeddingAdapter", lambda settings: embedding
    )
    monkeypatch.setattr(root_module, "QdrantAdapter", lambda settings, embedding: vector_repo)
    monkeypatch.setattr(root_module, "LocalLLMAdapter", lambda settings: llm)
    monkeypatch.setattr(root_module, "PyMuPDFAdapter", lambda settings: extractor)
    monkeypatch.setattr(root_module, "STTAdapter", lambda model_size, device: stt)

    return {
        "embedding": embedding,
        "vector_repo": vector_repo,
        "llm": llm,
        "extractor": extractor,
        "stt": stt,
    }


def test_composition_root_build_wires_dependencies(patched_adapters: dict[str, object]) -> None:
    from src.infrastructure.config.settings import Settings

    real_settings = Settings()
    ctx = CompositionRoot(settings=real_settings).build()  # type: ignore[arg-type]

    assert ctx.settings is real_settings
    assert ctx.embedding is patched_adapters["embedding"]
    assert ctx.vector_repo is patched_adapters["vector_repo"]
    assert ctx.llm is patched_adapters["llm"]
    assert ctx.extractor is patched_adapters["extractor"]
    assert ctx.stt is patched_adapters["stt"]
    assert ctx.ingest_use_case is not None
    assert ctx.orchestrate_use_case is not None
    assert ctx.manage_sources_use_case is not None


def test_composition_root_defaults_settings() -> None:
    with pytest.MonkeyPatch.context() as mp:
        from src.infrastructure.composition import root as root_module

        mp.setattr(root_module, "SentenceTransformerEmbeddingAdapter", lambda settings: object())
        mp.setattr(root_module, "QdrantAdapter", lambda settings, embedding: object())
        mp.setattr(root_module, "LocalLLMAdapter", lambda settings: object())
        mp.setattr(root_module, "PyMuPDFAdapter", lambda settings: object())
        mp.setattr(root_module, "STTAdapter", lambda model_size, device: object())
        ctx = CompositionRoot().build()
        assert ctx.settings is not None


def test_composition_root_injects_vlm_engine_into_ingest_when_enabled(
    patched_adapters: dict[str, object],
) -> None:
    from src.infrastructure.config.settings import Settings

    real_settings = Settings(_env_file=None, ingest_vlm_enrichment_enabled=True)
    ctx = CompositionRoot(settings=real_settings).build()  # type: ignore[arg-type]

    ingest = ctx.ingest_use_case
    assert getattr(ingest, "_llm_engine", None) is patched_adapters["llm"]


def test_composition_root_omits_vlm_engine_when_disabled(
    patched_adapters: dict[str, object],
) -> None:
    from src.infrastructure.config.settings import Settings

    real_settings = Settings(_env_file=None, ingest_vlm_enrichment_enabled=False)
    ctx = CompositionRoot(settings=real_settings).build()  # type: ignore[arg-type]

    assert getattr(ctx.ingest_use_case, "_llm_engine", None) is None
