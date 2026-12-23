"""TDD: template-logo recurrence filtering for visual evidence (P3.D)."""

from __future__ import annotations

import pytest

from src.domain.services.visual_template_filter import (
    DISCARD_DECORATIVE,
    DISCARD_DEDUPLICATED,
    DISCARD_TEMPLATE_RATIO,
    DISCARD_TENANT_MISMATCH,
    TemplateFilterConfig,
    VisualAssetOccurrence,
    plan_visual_gallery,
    query_targets_identity,
)


def _occurrence(
    *,
    page: int,
    document_pages: int,
    digest: str = "logo-digest",
    document: str = "doc-1",
    tenant: str = "tenant-a",
    path: str = "/assets/logo.png",
    vision_path: str | None = None,
    kind: str = "figure",
    treatment: str = "vlm_deep_analysis",
    width: int = 200,
    height: int = 120,
    page_height: float = 0.0,
    top: float = 0.0,
    bottom: float = 0.0,
) -> VisualAssetOccurrence:
    return VisualAssetOccurrence(
        tenant_id=tenant,
        document_key=document,
        asset_digest=digest,
        image_path=path,
        thumbnail_path=path,
        vision_path=vision_path,
        page=page,
        document_pages=document_pages,
        visual_kind=kind,
        visual_treatment=treatment,
        width=width,
        height=height,
        page_height=page_height,
        image_top=top,
        image_bottom=bottom,
    )


def test_ratio_counts_distinct_pages_not_occurrences() -> None:
    occurrences = [
        _occurrence(page=1, document_pages=10, kind="decorative"),
        _occurrence(page=1, document_pages=10, kind="decorative"),
        _occurrence(page=2, document_pages=10, kind="decorative"),
        _occurrence(page=3, document_pages=10, kind="decorative"),
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=3),
    )

    assert plan.groups == 1
    assert plan.template_groups == 1
    assert plan.discarded_decorative == 4
    assert plan.kept == ()


def test_same_distinct_pages_do_not_recur_on_longer_document() -> None:
    occurrences = [
        _occurrence(page=1, document_pages=20, kind="decorative"),
        _occurrence(page=2, document_pages=20, kind="decorative"),
        _occurrence(page=3, document_pages=20, kind="decorative"),
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=3),
    )

    assert plan.template_groups == 0
    assert len(plan.kept) == 1
    assert plan.discarded_deduplicated == 2


def test_minimum_distinct_pages_protects_short_documents() -> None:
    occurrences = [
        _occurrence(page=1, document_pages=2, kind="decorative"),
        _occurrence(page=2, document_pages=2, kind="decorative"),
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.1, min_distinct_pages=3),
    )

    assert plan.template_groups == 0
    assert len(plan.kept) == 1
    assert plan.discarded_deduplicated == 1


def test_reused_technical_diagram_is_preserved_without_template_signals() -> None:
    occurrences = [
        _occurrence(page=page, document_pages=10, width=900, height=600) for page in range(1, 6)
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=3),
    )

    assert plan.template_groups == 0
    assert len(plan.kept) == 1  # kept by rule, then deduplicated by analysis path
    assert plan.discarded_deduplicated == 4


def test_small_scale_corroborates_template_exclusion() -> None:
    occurrences = [
        _occurrence(page=page, document_pages=10, width=64, height=64) for page in range(1, 6)
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=3, small_scale_px=96),
    )

    assert plan.template_groups == 1
    assert plan.discarded_template_ratio == 5
    assert plan.kept == ()


def test_header_footer_band_corroborates_template_exclusion() -> None:
    occurrences = [
        _occurrence(
            page=page,
            document_pages=10,
            width=900,
            height=600,
            page_height=1000.0,
            top=40.0,
            bottom=90.0,
        )
        for page in range(1, 5)
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=3),
    )

    assert plan.template_groups == 1
    assert plan.discarded_template_ratio == 4


def test_intent_exception_keeps_identity_assets() -> None:
    occurrences = [
        _occurrence(page=page, document_pages=10, kind="decorative") for page in range(1, 4)
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=3),
        intent_exception=True,
    )

    assert plan.intent_exception is True
    assert plan.template_groups == 0
    assert len(plan.kept) == 1  # three occurrences kept, then deduplicated


def test_tenant_mismatch_is_discarded_before_grouping() -> None:
    occurrences = [
        _occurrence(page=1, document_pages=10, tenant="tenant-b"),
        _occurrence(page=1, document_pages=10, tenant="tenant-a", path="/assets/a.png"),
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=1),
        current_tenant="tenant-a",
    )

    assert plan.discarded_tenant == 1
    assert plan.groups == 1
    assert all(occurrence.tenant_id == "tenant-a" for occurrence in plan.kept)


def test_final_gallery_is_deduplicated_by_analysis_identity() -> None:
    occurrences = [
        _occurrence(page=1, document_pages=10, document="doc-1", digest="", path="/a.png"),
        _occurrence(page=1, document_pages=10, document="doc-2", digest="", path="/a.png"),
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.9, min_distinct_pages=5),
    )

    assert plan.groups == 2
    assert len(plan.kept) == 1
    assert plan.discarded_deduplicated == 1
    assert plan.discard_counts()[DISCARD_DEDUPLICATED] == 1


def test_unknown_document_pages_degrades_to_no_exclusion() -> None:
    occurrences = [
        _occurrence(page=page, document_pages=0, kind="decorative") for page in range(1, 5)
    ]
    plan = plan_visual_gallery(
        occurrences,
        TemplateFilterConfig(page_ratio=0.1, min_distinct_pages=2),
    )

    assert plan.pages_unknown == 1
    assert plan.template_groups == 0
    assert len(plan.kept) == 1


def test_closed_discard_taxonomy_is_reported() -> None:
    plan = plan_visual_gallery(
        [_occurrence(page=page, document_pages=10, kind="decorative") for page in range(1, 4)],
        TemplateFilterConfig(page_ratio=0.25, min_distinct_pages=3),
    )
    counts = plan.discard_counts()

    assert counts[DISCARD_DECORATIVE] == 3
    assert counts[DISCARD_TEMPLATE_RATIO] == 0
    assert counts[DISCARD_TENANT_MISMATCH] == 0
    assert plan.discarded_total == 3


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("muéstrame la portada del manual", True),
        ("quién es el autor de este documento", True),
        ("logo de la institución", True),
        ("escudo de la facultad", True),
        ("explica el diagrama de inferencia", False),
        ("convencional WWT (CAS)", False),
    ],
)
def test_query_identity_intent(query: str, expected: bool) -> None:
    assert query_targets_identity(query) is expected


@pytest.mark.parametrize("ratio", [0.0, -0.1, 1.1])
def test_invalid_page_ratio_is_rejected(ratio: float) -> None:
    with pytest.raises(ValueError):
        TemplateFilterConfig(page_ratio=ratio)
