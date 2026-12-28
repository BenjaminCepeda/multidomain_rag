# Spec anchor: [[spec-phase4-a-ingest-integrity]] §13 (Adenda E)
"""TDD RED: invalidate ingest cache/reference state and verify composition wiring."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import src.infrastructure.composition.root as root_mod
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.ports.visual_enrichment_cache import VisualEnrichmentCacheKey
from src.infrastructure.config.settings import Settings


def _key(tenant_id: str) -> VisualEnrichmentCacheKey:
    return VisualEnrichmentCacheKey(
        tenant_id=tenant_id,
        asset_sha256="b" * 64,
        policy_version="v1",
        transform_version=1,
        visual_kind="table",
    )


def test_ingest_invalidate_runtime_state_clears_cache_and_reference_latency() -> None:
    settings = Settings(_env_file=None, visual_enrichment_cache_enabled=True)
    uc = IngestManualUseCase(
        extractor=SimpleNamespace(),  # type: ignore[arg-type]
        repository=SimpleNamespace(),  # type: ignore[arg-type]
        embedding=SimpleNamespace(),  # type: ignore[arg-type]
        settings=settings,
    )
    assert uc._visual_cache is not None
    uc._visual_cache.put(_key("tenant-a"), {"representation_type": "table"})
    uc._visual_cache.put(_key("tenant-b"), {"representation_type": "table"})
    uc._reference_inference_ms["asset-a"] = 12_345.0

    uc.invalidate_runtime_state("tenant-a")

    assert uc._visual_cache.get(_key("tenant-a")) is None
    assert uc._visual_cache.get(_key("tenant-b")) == {"representation_type": "table"}
    assert uc._reference_inference_ms == {}


def test_composition_root_wires_purge_invalidation(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(root_mod, "STTAdapter", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(
        root_mod, "SentenceTransformerEmbeddingAdapter", lambda **kw: SimpleNamespace()
    )
    monkeypatch.setattr(root_mod, "QdrantAdapter", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(root_mod, "PyMuPDFAdapter", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(root_mod, "LocalLLMAdapter", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(root_mod, "FileContentionDiagnostics", lambda settings: SimpleNamespace())
    monkeypatch.setattr(root_mod, "FileRouterEvidenceStore", lambda settings: SimpleNamespace())

    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        tenant_id="tenant-alpha",
    )
    ctx = root_mod.CompositionRoot(settings).build()
    purgers = ctx.manage_sources_use_case._run_state_purgers
    invalidators = ctx.manage_sources_use_case._runtime_invalidators
    assert ctx.ingest_use_case in invalidators
    assert ctx.llm in invalidators
    assert len(purgers) == 2
