# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §13 · [[spec-phase4-c-visual-role-lifecycle]]
from dataclasses import dataclass
from typing import Any

from src.domain.models.router_diagnostics import RouterTurnEvidence
from src.domain.models.telemetry import PhaseTimings
from src.domain.services.query_intent import EXEMPT_CATEGORIES
from src.domain.services.vision_readiness import VISION_OUTCOMES


@dataclass(frozen=True)
class InboundPayloadDTO:
    """DTO inmutable para capturar la entrada multimedia del operador."""

    user_input: str
    image_path: str | None = None
    telemetry_meta: dict[str, Any] | None = None


@dataclass(frozen=True)
class VisualEvidenceDTO:
    """Immutable reference to an indexed visual asset rendered alongside an answer."""

    image_path: str
    image_title: str
    document_title: str
    page: int
    thumbnail_path: str | None = None
    original_path: str | None = None
    vision_path: str | None = None

    @property
    def display_path(self) -> str:
        """Small asset used in the chat history; the original stays on demand."""
        return self.thumbnail_path or self.image_path

    @property
    def analysis_path(self) -> str:
        """Smallest derivative suitable for the local vision model.

        The original resolution asset is kept for the UI and downloads; the
        model receives the optimized derivative to bound the request payload.
        """
        return self.vision_path or self.original_path or self.image_path

    @property
    def caption(self) -> str:
        label = self.image_title or "Imagen"
        source = self.document_title or "Documento"
        return f"{label} - {source} (pag. {self.page})"


@dataclass(frozen=True)
class OutboundResponseDTO:
    """DTO de salida que incluye la respuesta final y banderas de diagnóstico del sistema."""

    response_text: str
    is_degraded: bool
    used_tool: str
    error_log: str | None = None
    elapsed_seconds: float = 0.0
    timings: PhaseTimings | None = None
    visual_evidence: tuple[VisualEvidenceDTO, ...] = ()
    turn_id: str | None = None
    visual_coverage: str = "not_applicable"
    pending_visual_chunks: int = 0
    evidence_state: str = "unknown_degraded"
    degradation_code: str | None = None
    degraded_phase: str = "none"
    exempt_category: str = "none"
    vision_outcome: str = "none"
    router_evidence: RouterTurnEvidence | None = None

    def __post_init__(self) -> None:
        if self.evidence_state not in EVIDENCE_STATES:
            raise ValueError("unknown evidence state")
        if self.degraded_phase not in DEGRADED_PHASES:
            raise ValueError("unknown degraded phase")
        if self.exempt_category not in EXEMPT_CATEGORIES:
            raise ValueError("unknown exempt category")
        if self.vision_outcome not in VISION_OUTCOMES and self.vision_outcome != "none":
            raise ValueError("unknown vision outcome")


EVIDENCE_STATES = frozenset({"present", "absent", "unknown_degraded", "not_applicable"})
DEGRADED_PHASES = frozenset({"router", "embedding", "retrieval", "vision", "none"})
