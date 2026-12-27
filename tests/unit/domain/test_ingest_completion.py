"""TDD: SAD-16 completion, quarantine and retention invariants."""

from __future__ import annotations

from src.domain.services.hierarchical_persistence import (
    COMMIT_COMMITTED,
    COMMIT_FAILED,
    COMMIT_QUARANTINED,
    COMMIT_STAGED,
    INTEGRITY_ACCOUNTING_MISMATCH,
    INTEGRITY_OK,
    IngestionRunManifest,
    ManifestHeader,
    SubBatchIdentity,
    SubBatchRecord,
    VisualMaturityLedger,
)
from src.domain.services.ingest_completion import (
    COMPLETION_ABORTED,
    COMPLETION_COMMITTED,
    COMPLETION_PARTIAL,
    COMPLETION_QUARANTINED,
    RETENTION_CLEANED,
    RETENTION_CLEANUP_FAILED,
    RETENTION_DISABLED,
    RETENTION_RETAINED_QUARANTINE,
    RETENTION_RETAINED_UNCOMMITTED,
    CompletionEvidence,
    decide_completion,
    decide_retention,
    evidence_from_manifest,
)


def _header() -> ManifestHeader:
    return ManifestHeader(
        tenant_id="tenant-a",
        run_id="run1",
        source_digest="a" * 64,
        policy_version="1.1.0",
        transform_version="1.0.0",
    )


def _record(
    *,
    window_index: int = 0,
    sub_batch_index: int = 0,
    state: str = COMMIT_COMMITTED,
    chunk_ids: tuple[str, ...] = ("chunk-1",),
) -> SubBatchRecord:
    units = len(chunk_ids)
    if state == COMMIT_COMMITTED:
        persisted, maturity = units, VisualMaturityLedger(enriched=units)
    elif state == COMMIT_QUARANTINED:
        persisted, maturity = 0, VisualMaturityLedger(degraded=units)
    else:
        persisted, maturity = 0, VisualMaturityLedger(pending=units)
    return SubBatchRecord(
        identity=SubBatchIdentity(
            tenant_id="tenant-a",
            run_id="run1",
            window_index=window_index,
            attempt=0,
            sub_batch_index=sub_batch_index,
        ),
        chunk_ids=chunk_ids,
        persisted=persisted,
        maturity=maturity,
        state=state,
    )


def test_committed_requires_durable_close_and_integrity_ok() -> None:
    evidence = CompletionEvidence(
        run_closed=True,
        integrity_state=INTEGRITY_OK,
        sub_batches_committed=1,
        persisted_units=4,
    )

    assert decide_completion(evidence) == COMPLETION_COMMITTED


def test_unclosed_run_is_partial_not_completed() -> None:
    evidence = CompletionEvidence(run_closed=False, integrity_state=INTEGRITY_OK, persisted_units=4)

    assert decide_completion(evidence) == COMPLETION_PARTIAL


def test_zero_persisted_units_cannot_be_committed() -> None:
    evidence = CompletionEvidence(run_closed=True, integrity_state=INTEGRITY_OK, persisted_units=0)

    assert decide_completion(evidence) == COMPLETION_PARTIAL


def test_integrity_mismatch_forces_quarantine() -> None:
    evidence = CompletionEvidence(
        run_closed=True,
        integrity_state=INTEGRITY_ACCOUNTING_MISMATCH,
        persisted_units=4,
    )

    assert decide_completion(evidence) == COMPLETION_QUARANTINED


def test_quarantine_takes_precedence_over_abort() -> None:
    evidence = CompletionEvidence(
        run_closed=False,
        sub_batches_quarantined=1,
        aborted=True,
        persisted_units=0,
    )

    assert decide_completion(evidence) == COMPLETION_QUARANTINED


def test_abort_without_quarantine_is_aborted() -> None:
    evidence = CompletionEvidence(run_closed=False, aborted=True, persisted_units=0)

    assert decide_completion(evidence) == COMPLETION_ABORTED


def test_failed_sub_batch_prevents_committed() -> None:
    evidence = CompletionEvidence(
        run_closed=True,
        sub_batches_failed=1,
        persisted_units=3,
    )

    assert decide_completion(evidence) == COMPLETION_PARTIAL


def test_retention_is_allowed_only_when_committed() -> None:
    assert decide_retention(COMPLETION_COMMITTED, cleanup_enabled=True) == RETENTION_CLEANED
    assert (
        decide_retention(COMPLETION_PARTIAL, cleanup_enabled=True) == RETENTION_RETAINED_UNCOMMITTED
    )
    assert (
        decide_retention(COMPLETION_ABORTED, cleanup_enabled=True) == RETENTION_RETAINED_UNCOMMITTED
    )
    assert (
        decide_retention(COMPLETION_QUARANTINED, cleanup_enabled=True)
        == RETENTION_RETAINED_QUARANTINE
    )
    assert decide_retention(COMPLETION_COMMITTED, cleanup_enabled=False) == RETENTION_DISABLED
    assert (
        decide_retention(COMPLETION_COMMITTED, cleanup_enabled=True, cleanup_failed=True)
        == RETENTION_CLEANUP_FAILED
    )


def test_evidence_from_manifest_counts_committed_window() -> None:
    manifest = IngestionRunManifest(header=_header(), records=(_record(state=COMMIT_COMMITTED),))
    evidence = evidence_from_manifest(
        manifest, run_closed=True, sub_batches_committed=1, persisted_units=1
    )

    assert evidence.windows_committed == 1
    assert decide_completion(evidence) == COMPLETION_COMMITTED


def test_evidence_from_manifest_counts_quarantined_window() -> None:
    manifest = IngestionRunManifest(header=_header(), records=(_record(state=COMMIT_QUARANTINED),))
    evidence = evidence_from_manifest(manifest, run_closed=True, persisted_units=0)

    assert evidence.windows_quarantined == 1
    assert decide_completion(evidence) == COMPLETION_QUARANTINED


def test_partial_window_blocks_completion() -> None:
    manifest = IngestionRunManifest(
        header=_header(),
        records=(
            _record(window_index=0, sub_batch_index=0, state=COMMIT_COMMITTED),
            _record(window_index=0, sub_batch_index=1, state=COMMIT_FAILED),
        ),
    )
    evidence = evidence_from_manifest(manifest, run_closed=True, persisted_units=1)

    assert evidence.windows_partial == 1
    assert decide_completion(evidence) == COMPLETION_PARTIAL


def test_open_window_blocks_completion() -> None:
    manifest = IngestionRunManifest(header=_header(), records=(_record(state=COMMIT_STAGED),))
    evidence = evidence_from_manifest(manifest, run_closed=True, persisted_units=0)

    assert evidence.windows_open == 1
    assert decide_completion(evidence) == COMPLETION_PARTIAL
