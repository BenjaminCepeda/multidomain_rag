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

# Spec anchor: [[spec-phase4-a-ingest-integrity]] §12 (Adenda D v2)
PROJECTION_LOADED = "loaded"
PROJECTION_NOT_LOADED = "not_loaded"
PROJECTION_STATES = frozenset({PROJECTION_LOADED, PROJECTION_NOT_LOADED})
PROJECTION_REASON_ORDER = (
    "none",
    "aborted",
    "quarantined_without_base",
    "no_committed_units",
    "integrity_mismatch",
    "accounting_mismatch",
)
ACCOUNTING_SQUARE = "square"
ACCOUNTING_MISMATCH = "mismatch"
ACCOUNTING_STATES = frozenset({ACCOUNTING_SQUARE, ACCOUNTING_MISMATCH})

VISUAL_COVERAGE_COMPLETE = "complete"
VISUAL_COVERAGE_PARTIAL = "partial"
VISUAL_COVERAGE_DEFERRED = "deferred"
VISUAL_COVERAGE_QUARANTINED = "quarantined"
VISUAL_COVERAGE_STATES = frozenset(
    {
        VISUAL_COVERAGE_COMPLETE,
        VISUAL_COVERAGE_PARTIAL,
        VISUAL_COVERAGE_DEFERRED,
        VISUAL_COVERAGE_QUARANTINED,
    }
)
VISUAL_DEFER_REASON_NONE = "none"
VISUAL_DEFER_REASON_BUDGET_EXHAUSTED = "visual_budget_exhausted"


@dataclass(frozen=True, slots=True)
class CatalogProjection:
    """Durable catalog visibility decision, bound exclusively to BASE commitment."""

    projection_state: str
    reason_code: str = PROJECTION_REASON_ORDER[0]

    def __post_init__(self) -> None:
        if self.projection_state not in PROJECTION_STATES:
            raise ValueError("unknown projection state")
        if self.reason_code not in PROJECTION_REASON_ORDER:
            raise ValueError("unknown projection reason")


@dataclass(frozen=True, slots=True)
class BaseVisualCommitPlan:
    """Window-local decision isolating degraded visual units from the base lane."""

    commit_base: bool
    base_chunk_count: int
    visual_quarantine_count: int

    def __post_init__(self) -> None:
        if min(self.base_chunk_count, self.visual_quarantine_count) < 0:
            raise ValueError("negative window counts")


def decide_catalog_projection(
    integrity_state: str,
    accounting: str,
    sub_batches_committed: int,
    persisted_units: int,
    quarantined_windows: int = 0,
    aborted: bool = False,
) -> CatalogProjection:
    """Decide catalog visibility from durable BASE commitment only (INV-A4 v2).

    Visual incompleteness is a separate dimension (``visual_coverage``) and must
    never turn a durably committed base into a false catalog negative. Equally,
    no catalog is ever projected without integrity, square accounting and at
    least one committed sub-batch with persisted units.
    """
    if accounting not in ACCOUNTING_STATES:
        raise ValueError("unknown accounting state")
    if min(sub_batches_committed, persisted_units, quarantined_windows) < 0:
        raise ValueError("projection counts must be >= 0")
    if aborted:
        return CatalogProjection(PROJECTION_NOT_LOADED, "aborted")
    if integrity_state != INTEGRITY_OK:
        return CatalogProjection(PROJECTION_NOT_LOADED, "integrity_mismatch")
    if accounting != ACCOUNTING_SQUARE:
        return CatalogProjection(PROJECTION_NOT_LOADED, "accounting_mismatch")
    if sub_batches_committed <= 0 or persisted_units <= 0:
        if quarantined_windows > 0:
            return CatalogProjection(PROJECTION_NOT_LOADED, "quarantined_without_base")
        return CatalogProjection(PROJECTION_NOT_LOADED, "no_committed_units")
    return CatalogProjection(PROJECTION_LOADED, "none")


def decide_visual_coverage(
    *,
    visual_units: int,
    degraded_retained: int,
    deferred_pending: int,
    quarantined_units: int,
) -> str:
    """Return the closed visual-coverage dimension of a run."""
    counts = (visual_units, degraded_retained, deferred_pending, quarantined_units)
    if min(counts) < 0 or max(counts[1:]) > visual_units:
        raise ValueError("invalid visual coverage counts")
    if quarantined_units > 0:
        return VISUAL_COVERAGE_QUARANTINED
    if deferred_pending > 0:
        return VISUAL_COVERAGE_DEFERRED
    if degraded_retained > 0:
        return VISUAL_COVERAGE_PARTIAL
    return VISUAL_COVERAGE_COMPLETE


def decide_visual_lane_deescalation(*, cooldown_budget_exhausted: bool) -> tuple[bool, str]:
    """Defer the visual lane only when the pacer's budget is exhausted (§11.4.3)."""
    if cooldown_budget_exhausted:
        return True, VISUAL_DEFER_REASON_BUDGET_EXHAUSTED
    return False, VISUAL_DEFER_REASON_NONE


def decide_base_visual_commit(window_total: int, degraded_in_window: int) -> BaseVisualCommitPlan:
    """Decide base commitment using strictly window-local counts (INV-A5 v2)."""
    if window_total < 0 or degraded_in_window < 0 or degraded_in_window > window_total:
        raise ValueError("degraded count must be within window bounds")
    base = window_total - degraded_in_window
    return BaseVisualCommitPlan(
        commit_base=base > 0,
        base_chunk_count=base,
        visual_quarantine_count=degraded_in_window,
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
    persisted_units: int = 0
    aborted: bool = False

    def __post_init__(self) -> None:
        if (
            self.integrity_state != INTEGRITY_OK
            and self.integrity_state not in INTEGRITY_REASON_ORDER
        ):
            raise ValueError("unknown integrity state")
        counts = (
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
        or evidence.persisted_units <= 0
    ):
        return COMPLETION_PARTIAL
    return COMPLETION_COMMITTED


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
        persisted_units=persisted_units,
        aborted=aborted,
    )
