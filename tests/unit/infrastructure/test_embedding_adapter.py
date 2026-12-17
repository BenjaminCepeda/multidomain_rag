"""Unit tests for the sentence-transformers embedding adapter."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.infrastructure.adapters.embedding_adapter import SentenceTransformerEmbeddingAdapter
from src.infrastructure.config.settings import Settings


def test_init_without_settings_uses_defaults() -> None:
    fake_model = MagicMock()
    fake_model.get_sentence_embedding_dimension.return_value = 4
    with patch(
        "src.infrastructure.adapters.embedding_adapter.SentenceTransformer",
        return_value=fake_model,
    ) as ctor:
        adapter = SentenceTransformerEmbeddingAdapter()
        assert adapter.model_name() == "BAAI/bge-m3"
        assert adapter.dimension() == 4
        ctor.assert_called()


def test_init_with_settings_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(embedding_model_name="m", embedding_vector_dim=8, hf_model_cache="/tmp/c")
    fake_model = MagicMock()
    fake_model.get_sentence_embedding_dimension.return_value = 8

    # First call fails, second succeeds (cpu fallback).
    with patch(
        "src.infrastructure.adapters.embedding_adapter.SentenceTransformer",
        side_effect=[RuntimeError("gpu"), fake_model],
    ):
        adapter = SentenceTransformerEmbeddingAdapter(settings=settings)
        assert adapter.model_name() == "m"
        assert adapter.dimension() == 8

    # DeviceFactory failure path.
    with (
        patch(
            "src.infrastructure.adapters.embedding_adapter.DeviceFactory.configure_sentence_transformers_device",
            side_effect=RuntimeError("dev"),
        ),
        patch(
            "src.infrastructure.adapters.embedding_adapter.SentenceTransformer",
            return_value=fake_model,
        ),
    ):
        adapter = SentenceTransformerEmbeddingAdapter(settings=settings)
        assert adapter is not None


def test_embed_text_and_batch() -> None:
    fake_model = MagicMock()
    fake_model.encode.side_effect = lambda text, **kw: (
        [0.1, 0.2] if isinstance(text, str) else [[0.1, 0.2], [0.3, 0.4]]
    )
    fake_model.get_sentence_embedding_dimension.return_value = 2

    with patch(
        "src.infrastructure.adapters.embedding_adapter.SentenceTransformer", return_value=fake_model
    ):
        adapter = SentenceTransformerEmbeddingAdapter(model_name="m", expected_dim=2)
        vec = adapter.embed_text("hi")
        assert vec.values == (0.1, 0.2)
        batch = adapter.embed_batch(["a", "b"], batch_size=2)
        assert len(batch) == 2
        assert adapter.embed_batch([]) == []
        with pytest.raises(ValueError):
            adapter.embed_batch(["a"], batch_size=0)


def test_dimension_fallback_when_no_expected() -> None:
    fake_model = MagicMock()
    fake_model.get_sentence_embedding_dimension.return_value = None
    with patch(
        "src.infrastructure.adapters.embedding_adapter.SentenceTransformer", return_value=fake_model
    ):
        adapter = SentenceTransformerEmbeddingAdapter(model_name="m")
        assert adapter.dimension() == 0
