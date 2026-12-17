# Spec anchor: [[spec-contracts-schemas]] §10.3 · [[spec-multimodal-flows]] §8.2
"""Domain value objects for visual classification and treatment."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class VisualKind(StrEnum):
    FIGURE = "figure"
    TABLE = "table"
    FORMULA = "formula"
    CHART = "chart"
    DECORATIVE = "decorative"
    UNKNOWN = "unknown"


class VisualTreatment(StrEnum):
    VLM_DEEP_ANALYSIS = "vlm_deep_analysis"
    STRUCTURED_EXTRACT = "structured_extract"
    SKIP_DECORATIVE = "skip_decorative"
    FALLBACK_TEXT = "fallback_text"


@dataclass(frozen=True, slots=True)
class VisualClassification:
    visual_kind: VisualKind
    treatment: VisualTreatment
    confidence: float
    reason: str
    extracted_title_or_caption: str | None = None
    context_window: str | None = None

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0.0 and 1.0")
        if not self.reason.strip():
            raise ValueError("reason must not be empty")

    @property
    def is_decorative(self) -> bool:
        return self.visual_kind == VisualKind.DECORATIVE

    @property
    def skip_deep_analysis(self) -> bool:
        return self.treatment == VisualTreatment.SKIP_DECORATIVE
