# Spec anchor: [[spec-phase4-c-visual-role-lifecycle]] §5
"""Segregated passive port for vision residency and memory budget state."""

from abc import ABC, abstractmethod

from src.domain.services.vision_readiness import VisionReadiness


class IVisionReadinessProvider(ABC):
    """Read-only passive state for prospective vision activation (no inference)."""

    @abstractmethod
    def check_vision_readiness(self) -> VisionReadiness: ...
