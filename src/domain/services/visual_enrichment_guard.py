# Spec anchor: [[spec-contracts-schemas]] §10.10 · [[spec-multimodal-flows]] §8.9
"""Pure, tenant-partitioned guard against sustained VLM unavailability.

Only effective VLM inference outcomes update the failure streak. Cache reuse is
neutral: it never increments nor resets the streak, so repeated assets cannot
mask an outage or postpone the batch early abort.
"""

from __future__ import annotations

from threading import Lock

from src.domain.exceptions.core_errors import LLMInferenceError

UNAVAILABLE_REASONS = frozenset({"vlm_unavailable", "vlm_timeout", "vision_unsupported"})
DEFAULT_MAX_CONSECUTIVE_UNAVAILABLE = 2

SAFE_ABORT_MESSAGE = (
    "Ingesta bloqueada: el servicio de visión no está disponible de forma "
    "sostenida durante el enriquecimiento VLM. No se indexó un corpus "
    "parcialmente enriquecido."
)


class VisualEnrichmentGuard:
    """Thread-safe, per-tenant early-abort state machine for VLM inference."""

    def __init__(
        self, max_consecutive_unavailable: int = DEFAULT_MAX_CONSECUTIVE_UNAVAILABLE
    ) -> None:
        if max_consecutive_unavailable < 1:
            raise ValueError("max_consecutive_unavailable must be >= 1")
        self._threshold = max_consecutive_unavailable
        self._streaks: dict[str, int] = {}
        self._lock = Lock()

    def record_outcome(self, tenant_id: str, degraded: bool, reason_code: str) -> bool:
        """Record one effective VLM inference; return True when the tenant trips."""
        with self._lock:
            if degraded and reason_code in UNAVAILABLE_REASONS:
                streak = self._streaks.get(tenant_id, 0) + 1
                self._streaks[tenant_id] = streak
                return streak >= self._threshold
            self._streaks[tenant_id] = 0
            return False

    def is_blocked(self, tenant_id: str) -> bool:
        """Return True if this tenant's sustained-unavailability threshold was reached."""
        with self._lock:
            return self._streaks.get(tenant_id, 0) >= self._threshold

    def check_before_inference(self, tenant_id: str) -> None:
        """Fail fast before opening a VLM wait window when this tenant is blocked."""
        if self.is_blocked(tenant_id):
            raise LLMInferenceError(SAFE_ABORT_MESSAGE)
