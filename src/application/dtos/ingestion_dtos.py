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
    documents_processed: int
    chunks_indexed: int
    skipped_duplicates: int
    failed_files: tuple[str, ...]
    duration_seconds: float
    tenant_id: str = "default"
    run_id: str = ""
    completion_state: str = "unknown"
    retention_state: str = "none"
    integrity_state: str = "ok"
    accounting: str = "square"
    sub_batches_committed: int = 0
    visual_degraded: int = 0
    visual_deferred: int = 0
    visual_coverage: str = "complete"
    projection_state: str = "not_loaded"
    reason_code: str = "none"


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
