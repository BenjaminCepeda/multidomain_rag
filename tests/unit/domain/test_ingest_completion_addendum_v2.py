"""TDD: SAD-16 Adenda D v2 — catalog projection bound to durable BASE commitment.

Red battery for the corrected approach (spec §12): INV-A4 lives in the catalog
projection, not in the completion taxonomy. A run with committed base units
must project ``loaded`` even when visual items are degraded/deferred, and a
run without base commitment must never project ``loaded``.
"""

from __future__ import annotations

import pytest

from src.domain.services.hierarchical_persistence import INTEGRITY_OK
from src.domain.services.ingest_completion import (
    COMPLETION_COMMITTED,
    COMPLETION_PARTIAL,
    CompletionEvidence,
    decide_base_visual_commit,
    decide_catalog_projection,
    decide_completion,
    decide_visual_coverage,
    decide_visual_lane_deescalation,
)


def test_catalog_projection_loaded_with_durable_base_even_if_visual_degraded() -> None:
    """Falso negativo imposible: base comprometida => catálogo cargado."""
    projection = decide_catalog_projection(
        integrity_state=INTEGRITY_OK,
        accounting="square",
        sub_batches_committed=2,
        persisted_units=489,
        quarantined_windows=0,
        aborted=False,
    )
    assert projection.projection_state == "loaded"
    assert projection.reason_code == "none"


def test_catalog_projection_ignores_visual_incompleteness_by_design() -> None:
    """La proyección no recibe completion_state: la completitud visual nunca
    puede degradar la proyección de un catálogo con base comprometida."""
    projection = decide_catalog_projection(
        integrity_state=INTEGRITY_OK,
        accounting="square",
        sub_batches_committed=1,
        persisted_units=95,
    )
    assert projection.projection_state == "loaded"


def test_catalog_projection_not_loaded_without_base_commitment() -> None:
    no_base = decide_catalog_projection(
        integrity_state=INTEGRITY_OK,
        accounting="square",
        sub_batches_committed=0,
        persisted_units=0,
        quarantined_windows=1,
        aborted=False,
    )
    assert no_base.projection_state == "not_loaded"
    assert no_base.reason_code == "quarantined_without_base"

    zero_units = decide_catalog_projection(
        integrity_state=INTEGRITY_OK,
        accounting="square",
        sub_batches_committed=0,
        persisted_units=0,
        quarantined_windows=0,
        aborted=False,
    )
    assert zero_units.projection_state == "not_loaded"
    assert zero_units.reason_code == "no_committed_units"


@pytest.mark.parametrize(
    ("integrity", "accounting", "aborted", "reason"),
    [
        (INTEGRITY_OK, "square", True, "aborted"),
        ("mismatch", "square", False, "integrity_mismatch"),
        (INTEGRITY_OK, "mismatch", False, "accounting_mismatch"),
    ],
)
def test_catalog_projection_closed_negative_reasons(
    integrity: str, accounting: str, aborted: bool, reason: str
) -> None:
    projection = decide_catalog_projection(
        integrity_state=integrity,
        accounting=accounting,
        sub_batches_committed=1,
        persisted_units=10,
        quarantined_windows=0,
        aborted=aborted,
    )
    assert projection.projection_state == "not_loaded"
    assert projection.reason_code == reason


def test_catalog_projection_rejects_unknown_accounting() -> None:
    with pytest.raises(ValueError):
        decide_catalog_projection(
            integrity_state=INTEGRITY_OK,
            accounting="bogus",
            sub_batches_committed=1,
            persisted_units=1,
        )


def test_visual_coverage_dimension_is_closed_and_ordered() -> None:
    assert (
        decide_visual_coverage(
            visual_units=0, degraded_retained=0, deferred_pending=0, quarantined_units=0
        )
        == "complete"
    )
    assert (
        decide_visual_coverage(
            visual_units=10, degraded_retained=0, deferred_pending=0, quarantined_units=0
        )
        == "complete"
    )
    assert (
        decide_visual_coverage(
            visual_units=10, degraded_retained=3, deferred_pending=0, quarantined_units=0
        )
        == "partial"
    )
    assert (
        decide_visual_coverage(
            visual_units=10, degraded_retained=0, deferred_pending=4, quarantined_units=0
        )
        == "deferred"
    )
    assert (
        decide_visual_coverage(
            visual_units=10, degraded_retained=0, deferred_pending=0, quarantined_units=2
        )
        == "quarantined"
    )
    with pytest.raises(ValueError):
        decide_visual_coverage(
            visual_units=10, degraded_retained=-1, deferred_pending=0, quarantined_units=0
        )
    with pytest.raises(ValueError):
        decide_visual_coverage(
            visual_units=8, degraded_retained=9, deferred_pending=0, quarantined_units=0
        )


def test_visual_lane_deescalation_defers_only_on_budget_exhaustion() -> None:
    should_defer, reason = decide_visual_lane_deescalation(cooldown_budget_exhausted=True)
    assert should_defer is True
    assert reason == "visual_budget_exhausted"

    should_defer, reason = decide_visual_lane_deescalation(cooldown_budget_exhausted=False)
    assert should_defer is False
    assert reason == "none"


def test_base_visual_commit_uses_window_local_counts() -> None:
    """Conteo POR VENTANA: el acumulado global jamás se compara contra una
    ventana (defecto v1: ValueError no controlado en multi-ventana)."""
    plan = decide_base_visual_commit(6, degraded_in_window=2)
    assert plan.commit_base is True
    assert plan.base_chunk_count == 4
    assert plan.visual_quarantine_count == 2

    all_degraded = decide_base_visual_commit(3, degraded_in_window=3)
    assert all_degraded.commit_base is False
    assert all_degraded.base_chunk_count == 0
    assert all_degraded.visual_quarantine_count == 3

    with pytest.raises(ValueError):
        decide_base_visual_commit(6, degraded_in_window=8)


def test_completion_semantics_from_delivery_b_stay_intact() -> None:
    """INV-A4 vive en la proyección: la completitud conserva la semántica de la
    Entrega B (sin requisito nuevo de sub-lotes)."""
    committed = decide_completion(
        CompletionEvidence(run_closed=True, integrity_state=INTEGRITY_OK, persisted_units=4)
    )
    assert committed == COMPLETION_COMMITTED

    partial = decide_completion(
        CompletionEvidence(run_closed=False, integrity_state=INTEGRITY_OK, persisted_units=4)
    )
    assert partial == COMPLETION_PARTIAL
