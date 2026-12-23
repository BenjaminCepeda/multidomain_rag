# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3b-decoupled-visual]]
"""Segregated contracts for pending visual selection, promotion and coverage.

Ingestion base depends on none of them; deferred enrichment depends on
selection and promotion; QA synthesis depends only on coverage.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence

from src.domain.models.document import ManualChunk
from src.domain.models.visual_coverage import VisualCoverage


class IPendingVisualSelector(ABC):
    """Select pending visual units scoped strictly to one tenant."""

    @abstractmethod
    def list_pending(self, tenant_id: str, limit: int) -> list[ManualChunk]: ...


class IVisualStatePromoter(ABC):
    """Promote the durable visual state of already re-indexed units."""

    @abstractmethod
    def promote(self, tenant_id: str, chunk_ids: Sequence[str], state: str) -> int: ...


class IVisualCoverageReader(ABC):
    """Report consolidated vs pending visual transcription for synthesis."""

    @abstractmethod
    def coverage(self, chunks: Sequence[ManualChunk]) -> VisualCoverage: ...
