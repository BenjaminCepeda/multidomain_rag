"""TDD: visual maturity states and query coverage (P3.B)."""

from __future__ import annotations

import pytest

from src.domain.models.document import ManualChunk
from src.domain.models.ids import ChunkId
from src.domain.models.visual_coverage import (
    COVERAGE_COMPLETE,
    COVERAGE_NOT_APPLICABLE,
    COVERAGE_PARTIAL,
    VISUAL_STATE_CONSOLIDATED,
    VISUAL_STATE_PENDING,
)
from src.domain.services.visual_coverage import (
    MetadataVisualCoverageReader,
    assess_visual_coverage,
    coverage_annotation,
    visual_state,
    with_visual_state,
)


def _chunk(*, visual: bool = True, metadata: dict[str, str] | None = None) -> ManualChunk:
    return ManualChunk(
        chunk_id=ChunkId("c1"),
        content="[IMAGEN] figura",
        is_visual=visual,
        metadata=metadata or {},
    )


def test_text_chunk_is_not_applicable() -> None:
    coverage = assess_visual_coverage([_chunk(visual=False)])

    assert coverage.state == COVERAGE_NOT_APPLICABLE
    assert coverage.retrieved_visual == 0
    assert not coverage.has_partial


def test_visual_without_state_is_pending_and_partial() -> None:
    chunk = _chunk()

    assert visual_state(chunk) == VISUAL_STATE_PENDING
    coverage = assess_visual_coverage([chunk])
    assert coverage.state == COVERAGE_PARTIAL
    assert coverage.pending_visual == 1
    assert coverage_annotation(chunk) == "COBERTURA_VISUAL: pending"


def test_consolidated_state_is_complete_and_not_annotated() -> None:
    chunk = with_visual_state(_chunk(), VISUAL_STATE_CONSOLIDATED)

    assert visual_state(chunk) == VISUAL_STATE_CONSOLIDATED
    coverage = assess_visual_coverage([chunk])
    assert coverage.state == COVERAGE_COMPLETE
    assert coverage.consolidated_visual == 1
    assert coverage_annotation(chunk) is None


def test_legacy_vlm_representation_counts_as_consolidated() -> None:
    chunk = _chunk(metadata={"visual_representation_source": "vlm"})

    assert visual_state(chunk) == VISUAL_STATE_CONSOLIDATED
    assert assess_visual_coverage([chunk]).state == COVERAGE_COMPLETE


def test_partial_coverage_aggregates_fragments_and_document() -> None:
    chunks = [
        with_visual_state(_chunk(), VISUAL_STATE_CONSOLIDATED),
        _chunk(metadata={"visual_enrichment_state": "deferred"}),
        _chunk(visual=False),
    ]
    coverage = assess_visual_coverage(chunks)

    assert coverage.state == COVERAGE_PARTIAL
    assert coverage.retrieved_visual == 2
    assert coverage.consolidated_visual == 1
    assert coverage.pending_visual == 1


def test_unknown_state_is_rejected_when_marking() -> None:
    with pytest.raises(ValueError):
        with_visual_state(_chunk(), "invented")


def test_metadata_reader_is_the_default_port_implementation() -> None:
    reader = MetadataVisualCoverageReader()

    assert reader.coverage([_chunk()]).state == COVERAGE_PARTIAL
    assert reader.coverage([]).state == COVERAGE_NOT_APPLICABLE
