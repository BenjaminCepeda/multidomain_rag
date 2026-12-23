# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3b-decoupled-visual]]
"""Closed visual maturity states and query coverage value object (P3.B).

Only ``consolidated`` accredits a visual transcription for synthesis. No field
carries document content, paths, prompts or model identifiers.
"""

from __future__ import annotations

from dataclasses import dataclass

VISUAL_ENRICHMENT_STATE_KEY = "visual_enrichment_state"

VISUAL_STATE_CONSOLIDATED = "consolidated"
VISUAL_STATE_PENDING = "pending"
VISUAL_STATE_DEFERRED = "deferred"
VISUAL_STATE_QUARANTINED = "quarantined"
VISUAL_STATE_NOT_APPLICABLE = "not_applicable"
VISUAL_STATES = frozenset(
    {
        VISUAL_STATE_CONSOLIDATED,
        VISUAL_STATE_PENDING,
        VISUAL_STATE_DEFERRED,
        VISUAL_STATE_QUARANTINED,
        VISUAL_STATE_NOT_APPLICABLE,
    }
)

COVERAGE_COMPLETE = "complete"
COVERAGE_PARTIAL = "partial"
COVERAGE_NOT_APPLICABLE = "not_applicable"
COVERAGE_STATES = frozenset({COVERAGE_COMPLETE, COVERAGE_PARTIAL, COVERAGE_NOT_APPLICABLE})


@dataclass(frozen=True, slots=True)
class VisualCoverage:
    """Aggregate visual transcription coverage of one retrieved context."""

    state: str = COVERAGE_NOT_APPLICABLE
    retrieved_visual: int = 0
    consolidated_visual: int = 0
    pending_visual: int = 0

    def __post_init__(self) -> None:
        if self.state not in COVERAGE_STATES:
            raise ValueError("unknown visual coverage state")
        if min(self.retrieved_visual, self.consolidated_visual, self.pending_visual) < 0:
            raise ValueError("negative coverage count")
        if self.consolidated_visual + self.pending_visual != self.retrieved_visual:
            raise ValueError("visual coverage does not square")

    @property
    def has_partial(self) -> bool:
        return self.state == COVERAGE_PARTIAL

    def to_mapping(self) -> dict[str, int | str]:
        return {
            "state": self.state,
            "retrieved_visual": self.retrieved_visual,
            "consolidated_visual": self.consolidated_visual,
            "pending_visual": self.pending_visual,
        }
