"""RED: contract tests for the pure VLM eligibility/canonical-asset policy."""

from __future__ import annotations

from src.domain.models.document import ManualChunk
from src.domain.models.ids import ChunkId
from src.domain.models.visual import ALLOWED_VISUAL_ASSET_SUFFIXES
from src.domain.services.visual_enrichment import VLM_ENRICHMENT_POLICY_VERSION
from src.domain.services.visual_enrichment_policy import (
    VisualSkipReason,
    plan_visual_enrichment,
    resolve_visual_asset,
)


def _chunk(*, is_visual: bool = True, **metadata: object) -> ManualChunk:
    return ManualChunk(
        chunk_id=ChunkId(value="doc:root:1:0"),
        content="[IMAGEN] grafico",
        page=1,
        is_visual=is_visual,
        metadata=dict(metadata),
    )


def test_canonical_asset_prefers_vision_derivative_over_original() -> None:
    chunk = _chunk(
        visual_kind="chart",
        vision_path="/assets/derivado.png",
        image_path="/assets/original.png",
    )

    asset = resolve_visual_asset(chunk)

    assert asset is not None
    assert asset.path == "/assets/derivado.png"
    assert asset.field == "vision_path"


def test_canonical_asset_uses_first_element_of_plural_fields() -> None:
    chunk = _chunk(
        visual_kind="figure",
        vision_paths="/assets/primero.png|/assets/segundo.png",
        image_paths="/assets/original.png",
    )

    asset = resolve_visual_asset(chunk)

    assert asset is not None
    assert asset.path == "/assets/primero.png"
    assert asset.field == "vision_paths"


def test_thumbnails_are_never_canonical_assets() -> None:
    chunk = _chunk(visual_kind="figure", thumb_path="/assets/miniatura.jpg")

    asset = resolve_visual_asset(chunk)
    plan = plan_visual_enrichment(chunk)

    assert asset is None
    assert plan.eligible is False
    assert plan.skip_reason is VisualSkipReason.THUMBNAIL_ONLY


def test_unsupported_asset_extension_is_not_eligible() -> None:
    chunk = _chunk(visual_kind="figure", image_path="/assets/diagrama.svg")

    plan = plan_visual_enrichment(chunk)

    assert plan.skip_reason is VisualSkipReason.NO_ASSET
    assert ".png" in ALLOWED_VISUAL_ASSET_SUFFIXES


def test_eligibility_is_independent_of_degradation_and_context() -> None:
    rich_table = _chunk(
        visual_kind="table",
        visual_degraded=False,
        surrounding_text_context="Tabla con parametros nominales perfectamente descritos",
        image_path="/assets/tabla.png",
    )
    degraded_figure = _chunk(
        visual_kind="figure",
        visual_degraded=True,
        surrounding_text_context="Caption disponible",
        vision_path="/assets/figura.png",
    )

    rich_plan = plan_visual_enrichment(rich_table)
    degraded_plan = plan_visual_enrichment(degraded_figure)

    assert rich_plan.eligible is True
    assert rich_plan.pre_degraded is False
    assert rich_plan.has_context is True
    assert degraded_plan.eligible is True
    assert degraded_plan.pre_degraded is True
    assert degraded_plan.has_context is True
    assert rich_plan.skip_reason is None
    assert degraded_plan.skip_reason is None


def test_decorative_and_unknown_kinds_have_explicit_skip_reasons() -> None:
    decorative = _chunk(
        visual_kind="decorative",
        visual_treatment="skip_decorative",
        image_path="/assets/icono.png",
    )
    unsupported = _chunk(visual_kind="diagrama", image_path="/assets/otro.png")

    assert plan_visual_enrichment(decorative).skip_reason is VisualSkipReason.DECORATIVE
    assert plan_visual_enrichment(unsupported).skip_reason is VisualSkipReason.UNSUPPORTED_KIND


def test_non_visual_chunk_is_not_eligible() -> None:
    plan = plan_visual_enrichment(_chunk(is_visual=False, image_path="/assets/texto.png"))

    assert plan.eligible is False
    assert plan.skip_reason is VisualSkipReason.NOT_VISUAL


def test_chunk_enriched_with_current_policy_version_is_already_current() -> None:
    chunk = _chunk(
        visual_kind="chart",
        vision_path="/assets/grafico.png",
        visual_enrichment_policy_version=VLM_ENRICHMENT_POLICY_VERSION,
        visual_representation_source="vlm",
    )

    plan = plan_visual_enrichment(chunk)

    assert plan.eligible is False
    assert plan.skip_reason is VisualSkipReason.ALREADY_CURRENT
