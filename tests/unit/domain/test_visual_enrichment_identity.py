"""TDD: P2 canonical identity governance, single dispatch and artifact hygiene."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.domain.models.document import ManualChunk
from src.domain.models.ids import ChunkId, DocumentId
from src.domain.ports.visual_enrichment_cache import VisualEnrichmentCacheKey
from src.domain.services.visual_enrichment_identity import (
    ADMISSION_ADMIT,
    ADMISSION_DUPLICATE,
    ADMISSION_POLICY_OVERRIDE,
    VisualEnrichmentAdmission,
    VisualEnrichmentCheckpoint,
    plan_artifact_cleanup,
)


def _key(tenant_id: str = "t1", digest: str = "a" * 64) -> VisualEnrichmentCacheKey:
    return VisualEnrichmentCacheKey(
        tenant_id=tenant_id,
        asset_sha256=digest,
        policy_version="1.1.0",
        transform_version=1,
        visual_kind="table",
    )


def test_single_dispatch_per_unique_asset_within_window() -> None:
    admission = VisualEnrichmentAdmission()
    run_id = admission.run_id
    assert len(run_id) == 12
    admission.start_window("w0")
    first = admission.admit("t1", _key())
    assert first.action == ADMISSION_ADMIT
    assert first.unique_dispatch is True
    assert first.run_id == run_id
    assert first.window_id == "w0"
    duplicate = admission.admit("t1", _key())
    assert duplicate.action == ADMISSION_DUPLICATE
    assert duplicate.unique_dispatch is False
    assert admission.dispatch_count("w0") == 1

    admission.start_window("w1")
    assert admission.admit("t1", _key()).action == ADMISSION_ADMIT
    assert admission.dispatch_count("w1") == 1


def test_policy_override_is_auditable_and_tenant_isolated() -> None:
    admission = VisualEnrichmentAdmission()
    admission.start_window("w0")
    override = admission.admit("t1", _key(), force_reingest=True)
    assert override.action == ADMISSION_POLICY_OVERRIDE
    assert override.unique_dispatch is True
    assert admission.admit("t1", _key()).action == ADMISSION_DUPLICATE
    assert admission.admit("t2", _key(tenant_id="t2")).action == ADMISSION_ADMIT
    with pytest.raises(ValueError):
        admission.admit("t2", _key(tenant_id="t1"))


def test_checkpoint_is_immutable_and_never_persists_degraded() -> None:
    checkpoint = VisualEnrichmentCheckpoint(
        tenant_id="t1",
        run_id="r1",
        window_index=0,
        window_count=3,
        chunks_persisted=12,
    )
    assert checkpoint.degraded_persisted == 0
    assert checkpoint.accounting == "square"
    with pytest.raises(AttributeError):
        checkpoint.chunks_persisted = 99  # type: ignore[misc]


def test_artifact_cleanup_only_plans_derived_files_under_images_root(tmp_path: Path) -> None:
    root = tmp_path / "extracted_images"
    root.mkdir()
    derived = root / "doc_p1_i0_v1.png"
    thumb = root / "doc_p1_i0_t.jpg"
    derived.write_bytes(b"x")
    thumb.write_bytes(b"y")
    original = tmp_path / "original.png"
    original.write_bytes(b"z")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"e")
    link = root / "link.png"
    link.symlink_to(outside.resolve())

    def chunk(**metadata: object) -> ManualChunk:
        return ManualChunk(
            chunk_id=ChunkId("c"),
            content="t",
            document_id=DocumentId("d"),
            metadata=metadata,
        )

    chunks = [
        chunk(vision_path=str(derived), thumb_path=str(thumb), image_path=str(original)),
        chunk(vision_paths=f"{derived}|{link}", image_paths=str(outside)),
    ]
    planned = plan_artifact_cleanup(chunks, root)
    assert set(planned) == {str(derived.resolve()), str(thumb.resolve())}


def test_artifact_cleanup_excludes_protected_confirmed_window_artifacts(tmp_path: Path) -> None:
    root = tmp_path / "extracted_images"
    root.mkdir()
    pending = root / "pending.png"
    confirmed = root / "confirmed.png"
    pending.write_bytes(b"p")
    confirmed.write_bytes(b"c")

    def chunk(**metadata: object) -> ManualChunk:
        return ManualChunk(
            chunk_id=ChunkId("c"),
            content="t",
            document_id=DocumentId("d"),
            metadata=metadata,
        )

    planned = plan_artifact_cleanup(
        [chunk(vision_path=str(pending), thumb_path=str(confirmed))],
        root,
        exclude=[chunk(vision_path=str(confirmed))],
    )
    assert planned == (str(pending.resolve()),)
