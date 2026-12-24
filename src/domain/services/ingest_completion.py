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
