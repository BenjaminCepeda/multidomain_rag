# Spec anchor: [[spec-phase4-a-ingest-integrity]] · [[spec-contracts-schemas]]
"""Pure completion, quarantine and retention decisions for ingestion runs.

A run is never complete on the absence of exceptions alone: durable commit,
verified integrity and square accounting are required. Artifact retention is
derived from that terminal state so uncommitted or quarantined windows are
never purged silently. No filesystem, transport or tenant-boundary coupling.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.services.hierarchical_persistence import (
    INTEGRITY_OK,
    INTEGRITY_REASON_ORDER,
    RUN_QUARANTINED,
    WINDOW_COMMITTED,
    WINDOW_OPEN,
    WINDOW_PARTIAL,
    WINDOW_QUARANTINED,
    IngestionRunManifest,
)

COMPLETION_COMMITTED = "committed"
COMPLETION_PARTIAL = "partial"
COMPLETION_QUARANTINED = "quarantined"
COMPLETION_ABORTED = "aborted"
COMPLETION_STATES = frozenset(
    {COMPLETION_COMMITTED, COMPLETION_PARTIAL, COMPLETION_QUARANTINED, COMPLETION_ABORTED}
)

# Catalog/UI projection is a closed decision of the domain, never inferred by
# the presentation layer from the absence of an uncaught exception.
PROJECTION_LOADED = "loaded"
PROJECTION_NOT_LOADED = "not_loaded"
PROJECTION_STATES = frozenset({PROJECTION_LOADED, PROJECTION_NOT_LOADED})

ACCOUNTING_SQUARE = "square"
ACCOUNTING_MISMATCH = "mismatch"
ACCOUNTING_STATES = frozenset({ACCOUNTING_SQUARE, ACCOUNTING_MISMATCH})

VISUAL_COVERAGE_COMPLETE = "complete"
VISUAL_COVERAGE_PARTIAL = "partial"
VISUAL_COVERAGE_QUARANTINED = "quarantined"
VISUAL_COVERAGE_DEFERRED = "deferred"
VISUAL_COVERAGE_STATES = frozenset(
    {
        VISUAL_COVERAGE_COMPLETE,
        VISUAL_COVERAGE_PARTIAL,
        VISUAL_COVERAGE_QUARANTINED,
        VISUAL_COVERAGE_DEFERRED,
    }
)

RETENTION_CLEANED = "cleaned_committed"
RETENTION_RETAINED_UNCOMMITTED = "retained_uncommitted"
RETENTION_RETAINED_QUARANTINE = "retained_quarantine"
RETENTION_CLEANUP_FAILED = "cleanup_failed"
RETENTION_DISABLED = "disabled"
RETENTION_STATES = frozenset(
    {
        RETENTION_CLEANED,
        RETENTION_RETAINED_UNCOMMITTED,
        RETENTION_RETAINED_QUARANTINE,
        RETENTION_CLEANUP_FAILED,
        RETENTION_DISABLED,
    }
)


@dataclass(frozen=True, slots=True)
class CompletionEvidence:
    """Closed, Zero-Log-safe evidence used to decide a run's terminal state."""

    run_closed: bool
    integrity_state: str = INTEGRITY_OK
    sub_batches_failed: int = 0
    sub_batches_quarantined: int = 0
    windows_committed: int = 0
    windows_open: int = 0
    windows_partial: int = 0
    windows_quarantined: int = 0
    sub_batches_committed: int = 0
    persisted_units: int = 0
    aborted: bool = False

    def __post_init__(self) -> None:
        if (
            self.integrity_state != INTEGRITY_OK
            and self.integrity_state not in INTEGRITY_REASON_ORDER
        ):
            raise ValueError("unknown integrity state")
        counts = (
            self.sub_batches_committed,
            self.sub_batches_failed,
            self.sub_batches_quarantined,
            self.windows_committed,
            self.windows_open,
            self.windows_partial,
            self.windows_quarantined,
            self.persisted_units,
        )
        if min(counts) < 0:
            raise ValueError("completion counts must be >= 0")


def decide_completion(evidence: CompletionEvidence) -> str:
    """Return the terminal state implied by durable evidence, never by optimism."""
    if (
        evidence.windows_quarantined > 0
        or evidence.sub_batches_quarantined > 0
        or evidence.integrity_state != INTEGRITY_OK
    ):
        return COMPLETION_QUARANTINED
    if evidence.aborted:
        return COMPLETION_ABORTED
    if (
        not evidence.run_closed
        or evidence.sub_batches_failed > 0
        or evidence.windows_open > 0
        or evidence.windows_partial > 0
        or evidence.sub_batches_committed <= 0
        or evidence.persisted_units <= 0
    ):
        return COMPLETION_PARTIAL
    return COMPLETION_COMMITTED


@dataclass(frozen=True, slots=True)
class IngestionProjection:
    """Closed catalog/UI projection derived exclusively from durable commit."""

    projection_state: str
    reason_code: str
    completion_state: str

    def __post_init__(self) -> None:
        if self.projection_state not in PROJECTION_STATES:
            raise ValueError("unknown projection state")
        if self.completion_state not in COMPLETION_STATES:
            raise ValueError("unknown completion state")


def decide_projection(
    completion_state: str,
    *,
    integrity_state: str = INTEGRITY_OK,
    accounting: str = ACCOUNTING_SQUARE,
    sub_batches_committed: int = 0,
    persisted_units: int = 0,
) -> IngestionProjection:
    """Allow catalog 'loaded' only with durable, square, positive commitment."""
    if completion_state not in COMPLETION_STATES:
        raise ValueError("unknown completion state")
    if accounting not in ACCOUNTING_STATES:
        raise ValueError("unknown accounting state")
    if integrity_state != INTEGRITY_OK:
        reason = "integrity_mismatch"
    elif accounting != ACCOUNTING_SQUARE:
        reason = "accounting_mismatch"
    elif completion_state != COMPLETION_COMMITTED:
        reason = completion_state
    elif sub_batches_committed <= 0 or persisted_units <= 0:
        reason = "no_committed_units"
    else:
        return IngestionProjection(
            projection_state=PROJECTION_LOADED,
            reason_code="none",
            completion_state=completion_state,
        )
    return IngestionProjection(
        projection_state=PROJECTION_NOT_LOADED,
        reason_code=reason,
        completion_state=completion_state,
    )


@dataclass(frozen=True, slots=True)
class BaseVisualCommitPlan:
    """Closed isolation plan separating base commitment from visual degradation."""

    commit_base: bool
    base_chunk_count: int
    visual_quarantine_count: int
    visual_coverage: str
    run_close_state: str | None = None

    def __post_init__(self) -> None:
        if self.visual_coverage not in VISUAL_COVERAGE_STATES:
            raise ValueError("unknown visual coverage")
        if self.base_chunk_count < 0 or self.visual_quarantine_count < 0:
            raise ValueError("base/visual counts must be >= 0")


def decide_base_visual_commit(
    total_chunks: int, *, degraded_visual_count: int
) -> BaseVisualCommitPlan:
    """Isolate visual degradation to its items without cancelling valid base units."""
    if total_chunks < 0 or degraded_visual_count < 0 or degraded_visual_count > total_chunks:
        raise ValueError("invalid base/visual chunk counts")
    base_count = total_chunks - degraded_visual_count
    commit_base = base_count > 0
    if not commit_base:
        coverage = VISUAL_COVERAGE_QUARANTINED
        close_state = RUN_QUARANTINED
    elif degraded_visual_count == 0:
        coverage = VISUAL_COVERAGE_COMPLETE
        close_state = None
    else:
        coverage = VISUAL_COVERAGE_PARTIAL
        close_state = None
    return BaseVisualCommitPlan(
        commit_base=commit_base,
        base_chunk_count=base_count,
        visual_quarantine_count=degraded_visual_count,
        visual_coverage=coverage,
        run_close_state=close_state,
    )


def decide_retention(
    completion_state: str, *, cleanup_enabled: bool, cleanup_failed: bool = False
) -> str:
    """Return the retention outcome; purges require a durable committed run."""
    if completion_state not in COMPLETION_STATES:
        raise ValueError("unknown completion state")
    if not cleanup_enabled:
        return RETENTION_DISABLED
    if completion_state == COMPLETION_COMMITTED:
        return RETENTION_CLEANUP_FAILED if cleanup_failed else RETENTION_CLEANED
    if completion_state == COMPLETION_QUARANTINED:
        return RETENTION_RETAINED_QUARANTINE
    return RETENTION_RETAINED_UNCOMMITTED


def evidence_from_manifest(
    manifest: IngestionRunManifest | None,
    *,
    run_closed: bool,
    persisted_units: int,
    sub_batches_committed: int = 0,
    sub_batches_failed: int = 0,
    sub_batches_quarantined: int = 0,
    integrity_state: str = INTEGRITY_OK,
    aborted: bool = False,
    tenant_id: str | None = None,
) -> CompletionEvidence:
    """Project durable window states into completion evidence for one tenant/run."""
    if manifest is not None and tenant_id is not None and manifest.tenant_id != tenant_id:
        raise ValueError("manifest tenant mismatch")
    counts = {
        WINDOW_COMMITTED: 0,
        WINDOW_OPEN: 0,
        WINDOW_PARTIAL: 0,
        WINDOW_QUARANTINED: 0,
    }
    if manifest is not None:
        for window in manifest.windows():
            counts[window.state] = counts.get(window.state, 0) + 1
    return CompletionEvidence(
        run_closed=run_closed,
        integrity_state=integrity_state,
        sub_batches_failed=sub_batches_failed,
        sub_batches_quarantined=sub_batches_quarantined,
        windows_committed=counts[WINDOW_COMMITTED],
        windows_open=counts[WINDOW_OPEN],
        windows_partial=counts[WINDOW_PARTIAL],
        windows_quarantined=counts[WINDOW_QUARANTINED],
        sub_batches_committed=sub_batches_committed,
        persisted_units=persisted_units,
        aborted=aborted,
    )
