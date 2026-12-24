"""TDD: pure hierarchical persistence invariants for reentrant ingestion (P3.A)."""

from __future__ import annotations

import pytest

from src.domain.services.hierarchical_persistence import (
    COMMIT_COMMITTED,
    COMMIT_FAILED,
    COMMIT_QUARANTINED,
    INTEGRITY_ACCOUNTING_MISMATCH,
    INTEGRITY_CORRUPT_RECORD,
    INTEGRITY_DIGEST_MISMATCH,
    INTEGRITY_DUPLICATE_UNIT,
    INTEGRITY_TENANT_MISMATCH,
    WINDOW_COMMITTED,
    WINDOW_PARTIAL,
    WINDOW_QUARANTINED,
    IngestionRunManifest,
    ManifestHeader,
    SubBatchIdentity,
    SubBatchRecord,
    VisualMaturityLedger,
    build_run_id,
    compute_source_digest,
    plan_resume,
    verify_manifest,
)

TENANT = "tenant-a"
RUN = "run123abc"


def _header(*, tenant: str = TENANT, run: str = RUN) -> ManifestHeader:
    return ManifestHeader(
        tenant_id=tenant,
        run_id=run,
        source_digest="a" * 64,
        policy_version="1.1.0",
        transform_version="1.0.0",
    )


def _identity(
    *,
    window: int = 0,
    attempt: int = 0,
    sub: int = 0,
    tenant: str = TENANT,
    run: str = RUN,
) -> SubBatchIdentity:
    return SubBatchIdentity(
        tenant_id=tenant,
        run_id=run,
        window_index=window,
        attempt=attempt,
        sub_batch_index=sub,
    )


def _record(
    *,
    window: int = 0,
    attempt: int = 0,
    sub: int = 0,
    chunk_ids: tuple[str, ...] = ("c1",),
    persisted: int | None = None,
    maturity: VisualMaturityLedger | None = None,
    state: str = COMMIT_COMMITTED,
    retry_of: int | None = None,
) -> SubBatchRecord:
    ledger = maturity or VisualMaturityLedger(enriched=len(chunk_ids))
    return SubBatchRecord.create(
        identity=_identity(window=window, attempt=attempt, sub=sub),
        chunk_ids=chunk_ids,
        persisted=len(chunk_ids) if persisted is None else persisted,
        maturity=ledger,
        state=state,
        retry_of=retry_of,
    )


def _manifest(*records: SubBatchRecord, corrupt: int = 0) -> IngestionRunManifest:
    return IngestionRunManifest(header=_header(), records=records, corrupt_records=corrupt)


def test_run_identity_is_deterministic_and_content_scoped() -> None:
    first = build_run_id(TENANT, ("h1", "h2"), policy_version="1.1.0", transform_version="1.0.0")
    second = build_run_id(TENANT, ("h2", "h1"), policy_version="1.1.0", transform_version="1.0.0")
    other_tenant = build_run_id(
        "tenant-b", ("h1", "h2"), policy_version="1.1.0", transform_version="1.0.0"
    )
    other_policy = build_run_id(
        TENANT, ("h1", "h2"), policy_version="1.2.0", transform_version="1.0.0"
    )

    assert first == second
    assert first != other_tenant
    assert first != other_policy
    assert len(first) == 12


def test_source_digest_is_order_independent() -> None:
    assert compute_source_digest(("h1", "h2")) == compute_source_digest(("h2", "h1"))
    assert compute_source_digest(("h1",)) != compute_source_digest(("h2",))


def test_identifier_validation_rejects_traversal() -> None:
    with pytest.raises(ValueError):
        SubBatchIdentity(tenant_id="../escape", run_id=RUN, window_index=0)


def test_maturity_ledger_squares_against_requested_units() -> None:
    ledger = VisualMaturityLedger(plain=1, enriched=2, reused=1, degraded=1, pending=1)

    assert ledger.total == 6
    assert ledger.is_square(6)
    assert not ledger.is_square(5)
    assert ledger.plus(VisualMaturityLedger(enriched=1)).enriched == 3
    assert VisualMaturityLedger.from_mapping(ledger.to_mapping()) == ledger


def test_committed_record_is_square_and_trusted() -> None:
    record = _record(chunk_ids=("c1", "c2"))

    assert record.requested == 2
    assert record.failed == 0
    assert record.is_square
    assert record.trusted


def test_quarantined_record_accounts_degraded_units() -> None:
    record = _record(
        chunk_ids=("c1",),
        persisted=0,
        maturity=VisualMaturityLedger(degraded=1),
        state=COMMIT_QUARANTINED,
    )

    assert record.quarantined == 1
    assert record.is_square
    assert not record.trusted


def test_failed_record_stays_resumable_with_pending_units() -> None:
    record = _record(
        chunk_ids=("c1", "c2"),
        persisted=0,
        maturity=VisualMaturityLedger(pending=2),
        state=COMMIT_FAILED,
    )

    assert record.failed == 2
    assert record.is_square
    assert not record.trusted


def test_window_states_and_retry_supersession() -> None:
    manifest = _manifest(
        _record(sub=0, chunk_ids=("c1",)),
        _record(
            sub=1,
            chunk_ids=("c2",),
            persisted=0,
            maturity=VisualMaturityLedger(pending=1),
            state=COMMIT_FAILED,
        ),
        _record(sub=2, chunk_ids=("c2",), retry_of=1),
    )

    window = manifest.windows()[0]
    assert window.state == WINDOW_COMMITTED
    assert window.requested == 2
    assert [record.identity.sub_batch_index for record in window.records] == [0, 2]


def test_window_is_partial_when_a_sub_batch_failed() -> None:
    manifest = _manifest(
        _record(sub=0),
        _record(
            sub=1,
            persisted=0,
            maturity=VisualMaturityLedger(pending=1),
            state=COMMIT_FAILED,
        ),
    )
    assert manifest.windows()[0].state == WINDOW_PARTIAL


def test_one_retry_supersedes_every_failed_sub_batch_up_to_its_ceiling() -> None:
    manifest = _manifest(
        _record(sub=0, chunk_ids=("c1",)),
        _record(
            sub=1,
            chunk_ids=("c2",),
            persisted=0,
            maturity=VisualMaturityLedger(pending=1),
            state=COMMIT_FAILED,
        ),
        _record(
            sub=2,
            chunk_ids=("c3",),
            persisted=0,
            maturity=VisualMaturityLedger(pending=1),
            state=COMMIT_FAILED,
        ),
        _record(sub=3, chunk_ids=("c2", "c3"), retry_of=2),
    )

    window = manifest.windows()[0]
    assert window.state == WINDOW_COMMITTED
    assert window.requested == 3
    assert [record.identity.sub_batch_index for record in window.records] == [0, 3]


def test_window_is_quarantined_on_degraded_record() -> None:
    manifest = _manifest(
        _record(
            persisted=0,
            maturity=VisualMaturityLedger(degraded=1),
            state=COMMIT_QUARANTINED,
        )
    )
    assert manifest.windows()[0].state == WINDOW_QUARANTINED


def test_resume_plan_keeps_committed_units_and_retries_failures() -> None:
    manifest = _manifest(
        _record(sub=0, chunk_ids=("c1", "c2")),
        _record(
            sub=1,
            chunk_ids=("c3",),
            persisted=0,
            maturity=VisualMaturityLedger(pending=1),
            state=COMMIT_FAILED,
        ),
    )
    plan = plan_resume(manifest)
    window = plan.for_window(0)

    assert window is not None
    assert window.committed_chunk_ids == ("c1", "c2")
    assert window.retry_targets == (1,)
    assert window.next_sub_batch_index == 2
    assert not window.quarantined
    assert plan.committed_chunk_ids == frozenset({"c1", "c2"})


def test_resume_plan_bumps_attempt_for_quarantined_window() -> None:
    manifest = _manifest(
        _record(
            persisted=0,
            maturity=VisualMaturityLedger(degraded=1),
            state=COMMIT_QUARANTINED,
        )
    )
    plan = plan_resume(manifest)
    window = plan.for_window(0)

    assert window is not None
    assert window.quarantined
    assert window.attempt == 1
    assert window.next_sub_batch_index == 0
    assert plan.committed_chunk_ids == frozenset()


def test_manifest_roundtrip_preserves_records_and_digest() -> None:
    record = _record(chunk_ids=("c1", "c2"))
    restored = SubBatchRecord.from_mapping(record.to_mapping())

    assert restored == record
    assert restored.digest == record.digest


def test_valid_manifest_passes_integrity() -> None:
    report = verify_manifest(_manifest(_record()))

    assert report.is_valid
    assert report.state == "ok"
    assert report.windows == 1
    assert report.trusted_sub_batches == 1


def test_digest_mismatch_is_detected() -> None:
    record = _record()
    tampered = SubBatchRecord(
        identity=record.identity,
        chunk_ids=record.chunk_ids,
        persisted=record.persisted,
        maturity=record.maturity,
        state=record.state,
        retry_of=record.retry_of,
        digest="0" * 64,
    )
    report = verify_manifest(_manifest(tampered))

    assert not report.is_valid
    assert INTEGRITY_DIGEST_MISMATCH in report.reasons


def test_duplicate_unit_is_detected_within_window() -> None:
    manifest = _manifest(
        _record(sub=0, chunk_ids=("c1",)),
        _record(sub=1, chunk_ids=("c1",)),
    )
    report = verify_manifest(manifest)

    assert not report.is_valid
    assert INTEGRITY_DUPLICATE_UNIT in report.reasons


def test_accounting_mismatch_is_detected() -> None:
    record = _record(persisted=1, maturity=VisualMaturityLedger(enriched=1, plain=1))
    report = verify_manifest(_manifest(record))

    assert not report.is_valid
    assert INTEGRITY_ACCOUNTING_MISMATCH in report.reasons


def test_tenant_mismatch_is_detected() -> None:
    record = SubBatchRecord.create(
        identity=_identity(tenant="tenant-b"),
        chunk_ids=("c1",),
        persisted=1,
        maturity=VisualMaturityLedger(enriched=1),
    )
    report = verify_manifest(_manifest(record))

    assert not report.is_valid
    assert INTEGRITY_TENANT_MISMATCH in report.reasons


def test_corrupt_record_count_is_reported() -> None:
    report = verify_manifest(_manifest(_record(), corrupt=1))

    assert not report.is_valid
    assert INTEGRITY_CORRUPT_RECORD in report.reasons


def test_retry_of_superseded_sub_batch_verifies_as_square() -> None:
    manifest = _manifest(
        _record(sub=0, chunk_ids=("c1",)),
        _record(sub=1, chunk_ids=("c2",)),
        _record(
            sub=2,
            chunk_ids=("c3",),
            persisted=0,
            maturity=VisualMaturityLedger(pending=1),
            state=COMMIT_FAILED,
        ),
        _record(sub=3, chunk_ids=("c3",), retry_of=2),
    )

    report = verify_manifest(manifest)

    assert report.is_valid
    assert set(plan_resume(manifest).committed_chunk_ids) == {"c1", "c2", "c3"}
