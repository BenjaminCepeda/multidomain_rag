"""TDD: tenant-aware visual ledger in the vector store (P3.B)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.domain.models.document import ManualChunk
from src.domain.models.ids import ChunkId
from src.domain.models.visual_coverage import VISUAL_STATE_CONSOLIDATED, VISUAL_STATE_PENDING
from src.infrastructure.adapters.qdrant_adapter import QdrantAdapter
from src.infrastructure.config.settings import Settings


def _settings(**overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        qdrant_url="http://localhost:6333",
        qdrant_collection_name="coll",
        qdrant_timeout_seconds=1.0,
        qdrant_default_local_path="/tmp/q",
        embedding_vector_dim=4,
        embedding_model_name="m",
        hf_model_cache="/tmp/c",
        tenant_id="tenant-a",
    )
    base.update(overrides)
    return Settings(**base)


def _chunk() -> ManualChunk:
    return ManualChunk(
        chunk_id=ChunkId("c1"),
        content="text",
        page=1,
        is_visual=True,
        metadata={"source": "d.pdf", "file_hash": "h"},
    )


def _adapter(client: MagicMock) -> QdrantAdapter:
    with patch("src.infrastructure.adapters.qdrant_adapter.QdrantClient", return_value=client):
        return QdrantAdapter(settings=_settings(), embedding=MagicMock())


def test_payload_carries_tenant_and_visual_state() -> None:
    chunk = ManualChunk(
        chunk_id=ChunkId("c1"),
        content="text",
        is_visual=True,
        metadata={"visual_enrichment_state": VISUAL_STATE_PENDING},
    )
    payload = QdrantAdapter._build_payload(chunk, "tenant-a")

    assert payload["tenant_id"] == "tenant-a"
    assert payload["visual_enrichment_state"] == VISUAL_STATE_PENDING


def test_pending_selection_filters_by_tenant_and_state() -> None:
    client = MagicMock()
    client.collection_exists.return_value = True
    client.scroll.return_value = (
        [SimpleNamespace(id=1, payload={"chunk_id": "c1", "is_visual": True, "content": "x"})],
        None,
    )
    adapter = _adapter(client)

    pending = adapter.list_pending("tenant-a", limit=5)

    assert len(pending) == 1
    assert pending[0].is_visual
    _, kwargs = client.scroll.call_args
    keys = [condition.key for condition in kwargs["scroll_filter"].must]
    assert "tenant_id" in keys
    assert "visual_enrichment_state" in keys
    assert kwargs["limit"] == 5


def test_promotion_is_rejected_when_points_are_not_owned_by_tenant() -> None:
    client = MagicMock()
    client.collection_exists.return_value = True
    client.count.return_value = SimpleNamespace(count=0)
    adapter = _adapter(client)

    promoted = adapter.promote("tenant-a", ["c1"], VISUAL_STATE_CONSOLIDATED)

    assert promoted == 0
    client.set_payload.assert_not_called()


def test_promotion_updates_only_owned_points() -> None:
    client = MagicMock()
    client.collection_exists.return_value = True
    client.count.return_value = SimpleNamespace(count=1)
    adapter = _adapter(client)

    promoted = adapter.promote("tenant-a", ["c1"], VISUAL_STATE_CONSOLIDATED)

    assert promoted == 1
    _, kwargs = client.set_payload.call_args
    assert kwargs["payload"]["visual_enrichment_state"] == VISUAL_STATE_CONSOLIDATED
    count_filter = client.count.call_args.kwargs["count_filter"]
    assert any(getattr(condition, "key", None) == "tenant_id" for condition in count_filter.must)


def test_file_hash_dedup_is_tenant_aware_with_legacy_fallback() -> None:
    client = MagicMock()
    client.collection_exists.return_value = True
    client.count.return_value = SimpleNamespace(count=1)
    adapter = _adapter(client)

    assert adapter.exists_by_file_hash("h") is True
    count_filter = client.count.call_args.kwargs["count_filter"]
    assert any(getattr(condition, "key", None) == "tenant_id" for condition in count_filter.should)
    assert any(
        getattr(condition, "is_empty", None) is not None for condition in count_filter.should
    )


def test_unknown_promotion_state_is_rejected() -> None:
    client = MagicMock()
    client.collection_exists.return_value = True
    adapter = _adapter(client)

    try:
        adapter.promote("tenant-a", ["c1"], "invented")
    except ValueError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("unknown state must be rejected")
    client.set_payload.assert_not_called()
