"""TDD: SAD-16 Adenda D — INV-A4 (no false success) and INV-A5 (base/visual isolation)."""

from __future__ import annotations

import pytest

from src.domain.services.hierarchical_persistence import (
    INTEGRITY_OK,
    INTEGRITY_TENANT_MISMATCH,
    RUN_QUARANTINED,
)
from src.domain.services.ingest_completion import (
    COMPLETION_ABORTED,
    COMPLETION_COMMITTED,
    COMPLETION_PARTIAL,
    COMPLETION_QUARANTINED,
    PROJECTION_LOADED,
    PROJECTION_NOT_LOADED,
    CompletionEvidence,
    decide_base_visual_commit,
    decide_completion,
    decide_projection,
)


def test_zero_committed_sub_batches_never_declares_committed() -> None:
    evidence = CompletionEvidence(
        run_closed=True,
        integrity_state=INTEGRITY_OK,
        sub_batches_committed=0,
        windows_committed=0,
        persisted_units=0,
    )
    assert decide_completion(evidence) == COMPLETION_PARTIAL


def test_committed_requires_positive_sub_batches_and_persisted_units() -> None:
    clean = CompletionEvidence(
        run_closed=True,
        sub_batches_committed=2,
        windows_committed=1,
        persisted_units=40,
    )
    assert decide_completion(clean) == COMPLETION_COMMITTED
    assert (
        decide_completion(__import__("dataclasses").replace(clean, persisted_units=0))
        == COMPLETION_PARTIAL
    )
    assert (
        decide_completion(__import__("dataclasses").replace(clean, sub_batches_committed=0))
        == COMPLETION_PARTIAL
    )


@pytest.mark.parametrize(
    ("completion_state", "integrity", "accounting", "committed", "units", "reason"),
    [
        (COMPLETION_COMMITTED, INTEGRITY_OK, "square", 1, 10, "none"),
        (COMPLETION_QUARANTINED, INTEGRITY_OK, "square", 0, 0, "quarantined"),
        (COMPLETION_PARTIAL, INTEGRITY_OK, "square", 1, 10, "partial"),
        (COMPLETION_ABORTED, INTEGRITY_OK, "square", 0, 0, "aborted"),
        (COMPLETION_COMMITTED, INTEGRITY_TENANT_MISMATCH, "square", 1, 10, "integrity_mismatch"),
        (COMPLETION_COMMITTED, INTEGRITY_OK, "mismatch", 1, 10, "accounting_mismatch"),
        (COMPLETION_COMMITTED, INTEGRITY_OK, "square", 0, 0, "no_committed_units"),
    ],
)
def test_catalog_projection_is_driven_only_by_durable_commit(
    completion_state: str,
    integrity: str,
    accounting: str,
    committed: int,
    units: int,
    reason: str,
) -> None:
    projection = decide_projection(
        completion_state,
        integrity_state=integrity,
        accounting=accounting,
        sub_batches_committed=committed,
        persisted_units=units,
    )
    expected = PROJECTION_LOADED if reason == "none" else PROJECTION_NOT_LOADED
    assert projection.projection_state == expected
    assert projection.reason_code == reason
    assert projection.completion_state == completion_state


def test_visual_degradation_isolates_blast_radius_and_keeps_base_commit() -> None:
    plan = decide_base_visual_commit(total_chunks=90, degraded_visual_count=12)
    assert plan.commit_base is True
    assert plan.base_chunk_count == 78
    assert plan.visual_quarantine_count == 12
    assert plan.visual_coverage == "partial"
    assert plan.run_close_state is None  # base committed, visual incomplete -> partial / left_open


def test_all_visual_degraded_without_base_is_quarantined() -> None:
    plan = decide_base_visual_commit(total_chunks=12, degraded_visual_count=12)
    assert plan.commit_base is False
    assert plan.base_chunk_count == 0
    assert plan.run_close_state == RUN_QUARANTINED
    assert plan.visual_coverage == "quarantined"
