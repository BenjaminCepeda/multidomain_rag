"""Unit tests for the Qdrant adapter with a mocked client."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.ids import ChunkId, DocumentId
from src.infrastructure.adapters.qdrant_adapter import QdrantAdapter
from src.infrastructure.config.settings import Settings


def _settings(**overrides: object) -> Settings:
    base = dict(
        qdrant_url="http://localhost:6333",
        qdrant_collection_name="coll",
        qdrant_timeout_seconds=1.0,
        qdrant_default_local_path="/tmp/q",
        embedding_vector_dim=4,
        embedding_model_name="m",
        hf_model_cache="/tmp/c",
    )
    base.update(overrides)
    return Settings(**base)


def _chunk() -> ManualChunk:
    doc_id = DocumentId.from_source("/tmp/d.pdf")
    return ManualChunk(
        chunk_id=ChunkId.build(document_id=doc_id, section=None, page=1, index=0),
        content="hello",
        page=1,
        metadata={"source": "d.pdf", "file_hash": "h"},
    )


def test_constructor_remote_success_and_fallback() -> None:
    client = MagicMock()
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        adapter = QdrantAdapter(settings=_settings(), embedding=MagicMock())
        assert adapter._client is client

    failing = MagicMock()
    failing.get_collections.side_effect = RuntimeError("no")
    fallback = MagicMock()
    with patch(
        "src.infrastructure.adapters.qdrant_adapter.QdrantClient",
        side_effect=[failing, fallback],
    ):
        adapter = QdrantAdapter(settings=_settings(), embedding=MagicMock())
        assert adapter._client is fallback


def test_constructor_local_branch() -> None:
    client = MagicMock()
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        adapter = QdrantAdapter(settings=_settings(qdrant_url="/tmp/local"), embedding=MagicMock())
        assert adapter._client is client


def test_ensure_collection_and_has_data() -> None:
    client = MagicMock()
    client.collection_exists.return_value = False
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        adapter = QdrantAdapter(settings=_settings(), embedding=MagicMock())
        adapter._ensure_collection()
        client.create_collection.assert_called_once()
        adapter.ensure_collection(8)
        assert adapter._vector_dim == 8

    client2 = MagicMock()
    client2.collection_exists.return_value = True
    client2.count.return_value = SimpleNamespace(count=3)
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client2):
        adapter = QdrantAdapter(settings=_settings(), embedding=MagicMock())
        assert adapter.has_data() is True
        assert adapter.count() == 3


def test_upsert_and_exists_by_file_hash() -> None:
    client = MagicMock()
    client.collection_exists.return_value = True
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        embedding = MagicMock()
        embedding.embed_chunks.return_value = [MagicMock(to_list=lambda: [0.1, 0.2, 0.3, 0.4])]
        adapter = QdrantAdapter(settings=_settings(), embedding=embedding)
        chunk = _chunk()
        adapter.upsert([chunk], [EmbeddingVector(values=(0.1, 0.2, 0.3, 0.4))])
        client.upsert.assert_called_once()

        from src.domain.exceptions.core_errors import VectorStorageError

        with pytest.raises(VectorStorageError):
            adapter.upsert([chunk], [])

    client.count.return_value = SimpleNamespace(count=2)
    assert adapter.exists_by_file_hash("h") is True
    client.count.return_value = SimpleNamespace(count=0)
    assert adapter.exists_by_file_hash("") is False
    assert adapter.exists_by_id("x") is False


def test_search_reconstructs_chunks() -> None:
    client = MagicMock()
    hit = SimpleNamespace(
        id=1,
        payload={
            "chunk_id": "c1",
            "content": "text",
            "page": 2,
            "section": "s",
            "is_visual": True,
            "embedding_text": "emb",
            "source": "d.pdf",
        },
    )
    client.search.return_value = [hit]
    client.collection_exists.return_value = True
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        adapter = QdrantAdapter(settings=_settings(), embedding=MagicMock())
        results = adapter.search(
            EmbeddingVector(values=(0.1, 0.2, 0.3, 0.4)), limit=2, min_score=0.5
        )
        assert len(results) == 1
        assert results[0].content == "text"
        assert results[0].is_visual is True


def test_clear_list_sources_delete() -> None:
    client = MagicMock()
    client.collection_exists.side_effect = [True] + [False] * 10
    client.scroll.return_value = ([SimpleNamespace(payload={"source": "d.pdf"})], None)
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        adapter = QdrantAdapter(settings=_settings(), embedding=MagicMock())
        adapter.clear()
        client.delete_collection.assert_called_once()
        client.create_collection.assert_called()
        sources = adapter.list_sources()
        assert sources == ["d.pdf"]
        adapter.delete_by_source("d.pdf")
        client.delete.assert_called_once()


def test_backward_compatible_helpers() -> None:
    client = MagicMock()
    client.collection_exists.return_value = True
    client.search.return_value = []
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        embedding = MagicMock()
        embedding.embed_chunks.return_value = []
        embedding.embed_text.return_value = EmbeddingVector(values=(0.1, 0.2, 0.3, 0.4))
        adapter = QdrantAdapter(settings=_settings(), embedding=embedding)
        adapter.save_chunks([])
        assert adapter.search_similar("q", limit=1) == []
