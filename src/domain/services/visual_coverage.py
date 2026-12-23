# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3b-decoupled-visual]]
"""Pure visual coverage and maturity helpers shared by ingestion and QA.

No transport, filesystem, MaaS or infrastructure coupling.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from src.domain.models.document import ManualChunk
from src.domain.models.visual_coverage import (
    COVERAGE_COMPLETE,
    COVERAGE_NOT_APPLICABLE,
    COVERAGE_PARTIAL,
    VISUAL_ENRICHMENT_STATE_KEY,
    VISUAL_STATE_CONSOLIDATED,
    VISUAL_STATE_DEFERRED,
    VISUAL_STATE_NOT_APPLICABLE,
    VISUAL_STATE_PENDING,
    VISUAL_STATE_QUARANTINED,
    VISUAL_STATES,
    VisualCoverage,
)
from src.domain.ports.visual_enrichment_ledger import IVisualCoverageReader


def visual_state(chunk: ManualChunk) -> str:
    """Return the closed query state of one chunk.

    Legacy enriched chunks (prior phases) carry a VLM representation without
    the explicit state field; they are treated as consolidated. Any other
    visual chunk without a consolidated state is pending for synthesis.
    """
    if not chunk.is_visual:
        return VISUAL_STATE_NOT_APPLICABLE
    raw = chunk.metadata.get(VISUAL_ENRICHMENT_STATE_KEY)
    state = str(raw) if raw is not None else ""
    if state in {
        VISUAL_STATE_CONSOLIDATED,
        VISUAL_STATE_PENDING,
        VISUAL_STATE_DEFERRED,
        VISUAL_STATE_QUARANTINED,
    }:
        return state
    if chunk.metadata.get("visual_representation_source") == "vlm":
        return VISUAL_STATE_CONSOLIDATED
    return VISUAL_STATE_PENDING


def is_consolidated_for_query(chunk: ManualChunk) -> bool:
    return visual_state(chunk) == VISUAL_STATE_CONSOLIDATED


def assess_visual_coverage(chunks: Sequence[ManualChunk]) -> VisualCoverage:
    """Aggregate per-fragment coverage into the document-level contract."""
    visual = [chunk for chunk in chunks if chunk.is_visual]
    if not visual:
        return VisualCoverage(state=COVERAGE_NOT_APPLICABLE)
    consolidated = sum(1 for chunk in visual if is_consolidated_for_query(chunk))
    pending = len(visual) - consolidated
    state = COVERAGE_PARTIAL if pending else COVERAGE_COMPLETE
    return VisualCoverage(
        state=state,
        retrieved_visual=len(visual),
        consolidated_visual=consolidated,
        pending_visual=pending,
    )


def with_visual_state(chunk: ManualChunk, state: str) -> ManualChunk:
    """Return a copy tagged with a closed visual state (metadata only)."""
    if state not in VISUAL_STATES:
        raise ValueError("unknown visual state")
    metadata = dict(chunk.metadata)
    metadata[VISUAL_ENRICHMENT_STATE_KEY] = state
    return replace(chunk, metadata=metadata)


def coverage_annotation(chunk: ManualChunk) -> str | None:
    """Closed prompt marker for fragments lacking consolidated transcription."""
    if not chunk.is_visual:
        return None
    state = visual_state(chunk)
    if state == VISUAL_STATE_CONSOLIDATED:
        return None
    return f"COBERTURA_VISUAL: {state}"


class MetadataVisualCoverageReader(IVisualCoverageReader):
    """Default coverage reader over already-retrieved chunk metadata."""

    def coverage(self, chunks: Sequence[ManualChunk]) -> VisualCoverage:
        return assess_visual_coverage(chunks)
