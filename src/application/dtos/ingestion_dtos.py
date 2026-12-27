# Spec anchor: [[spec-phase4-c-visual-role-lifecycle]]
# src/application/dtos/ingestion_dtos.py
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class IngestionRequestDTO:
    file_paths: tuple[Path, ...]
    force_reindex: bool = False
    policy_override: str | None = None


@dataclass(frozen=True)
class IngestionResultDTO:
    """Zero-Log terminal result projected from the durable ingestion manifest.

    ``failed_files`` contains closed reason codes (never paths or document names).
    Terminal and projection fields are additive; when absent (legacy callers),
    presentation must treat the outcome as unknown / not loaded.
    """

    documents_processed: int
    chunks_indexed: int
    skipped_duplicates: int
    failed_files: tuple[str, ...]
    duration_seconds: float
    tenant_id: str | None = None
    run_id: str | None = None
    completion_state: str | None = None
    retention_state: str | None = None
    integrity_state: str | None = None
    accounting: str | None = None
    sub_batches_committed: int | None = None
    visual_degraded: int | None = None
    visual_coverage: str | None = None
    projection_state: str | None = None
    reason_code: str | None = None


@dataclass(frozen=True)
class DeferredVisualEnrichmentResultDTO:
    """Zero-Log outcome of one reentrant deferred visual enrichment pass."""

    selected: int = 0
    enriched: int = 0
    degraded: int = 0
    promoted: int = 0
    repaired: int = 0
    skipped_committed: int = 0
    batches_committed: int = 0
    batches_failed: int = 0
    duration_seconds: float = 0.0
    budget_exhausted: int = 0
    pause_ms: float = 0.0
    transport_ms: float = 0.0
    inference_ms: float = 0.0
    persist_ms: float = 0.0
    contention_state: str = "n/a"
    degradation_code: str | None = None
    vision_outcome: str = "none"
