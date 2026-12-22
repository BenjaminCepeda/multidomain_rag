# Spec anchor: [[spec-contracts-schemas]] §10.7 · [[spec-multimodal-flows]] §8.6
"""Pure policy for VLM ingestion eligibility and canonical visual artifacts.

This module is deliberately free of transport, filesystem, MaaS and infrastructure
dependencies. It reads chunk metadata only and returns closed reason codes so the
application layer can emit Zero-Log telemetry without leaking host paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePath

from src.domain.models.document import ManualChunk
from src.domain.models.visual import ALLOWED_VISUAL_ASSET_SUFFIXES, VisualKind, VisualTreatment

# Bump when eligibility, artifact resolution or enrichment metadata changes.
# Reindexing is required to invalidate chunks stamped with a previous version.
VLM_ENRICHMENT_POLICY_VERSION = "1.1.0"

# Bump when the canonical visual transform (e.g. render/resize/encoding) changes.
# Cache keys and reindexing must treat this as part of the derived asset identity.
VISUAL_TRANSFORM_VERSION = 1

VLM_ENRICHABLE_KINDS = frozenset(
    {
        VisualKind.TABLE,
        VisualKind.FORMULA,
        VisualKind.CHART,
        VisualKind.FIGURE,
        VisualKind.UNKNOWN,
    }
)

_CANONICAL_ASSET_FIELDS = ("vision_path", "vision_paths", "image_path", "image_paths")
_THUMBNAIL_ASSET_FIELDS = ("thumb_path", "thumb_paths")


class VisualSkipReason(StrEnum):
    """Closed vocabulary for omitting a chunk from VLM enrichment."""

    NOT_VISUAL = "not_visual"
    DECORATIVE = "decorative"
    UNSUPPORTED_KIND = "unsupported_kind"
    NO_ASSET = "no_asset"
    THUMBNAIL_ONLY = "thumbnail_only"
    ALREADY_CURRENT = "already_current"
    ASSET_MISSING = "asset_missing"
    UNEXPECTED_ERROR = "unexpected_error"


@dataclass(frozen=True, slots=True)
class VisualAssetRef:
    """Canonical artifact reference resolved from chunk metadata."""

    path: str
    field: str


@dataclass(frozen=True, slots=True)
class VisualEnrichmentPlan:
    """Decision for one chunk, independent of degradation/context heuristics."""

    eligible: bool
    visual_kind: VisualKind | None
    asset: VisualAssetRef | None
    skip_reason: VisualSkipReason | None
    pre_degraded: bool
    has_context: bool


def _metadata_paths(chunk: ManualChunk, field: str) -> list[str]:
    value = chunk.metadata.get(field)
    if not isinstance(value, str):
        return []
    return [item.strip() for item in value.split("|") if item.strip()]


def _has_allowed_suffix(path: str) -> bool:
    return PurePath(path).suffix.lower() in ALLOWED_VISUAL_ASSET_SUFFIXES


def resolve_visual_asset(chunk: ManualChunk) -> VisualAssetRef | None:
    """Resolve the single canonical artifact: vision derivative before original.

    Only metadata strings are inspected; no host-relative or implicit paths are
    constructed. Thumbnails are preview artifacts and are never returned here.
    """
    for field in _CANONICAL_ASSET_FIELDS:
        for path in _metadata_paths(chunk, field):
            if _has_allowed_suffix(path):
                return VisualAssetRef(path=path, field=field)
    return None


def _is_already_current(chunk: ManualChunk) -> bool:
    version = str(chunk.metadata.get("visual_enrichment_policy_version") or "")
    source = str(chunk.metadata.get("visual_representation_source") or "")
    return version == VLM_ENRICHMENT_POLICY_VERSION and source == "vlm"


def plan_visual_enrichment(chunk: ManualChunk) -> VisualEnrichmentPlan:
    """Decide eligibility using type/config-independent facts only.

    ``visual_degraded`` and ``surrounding_text_context`` are exposed as telemetry
    fields but never gate the decision: a non-degraded analytic chunk with rich
    context is as eligible as a degraded one with no context.
    """
    pre_degraded = bool(chunk.metadata.get("visual_degraded", False))
    has_context = bool(str(chunk.metadata.get("surrounding_text_context", "")).strip())

    def skipped(
        reason: VisualSkipReason, visual_kind: VisualKind | None = None
    ) -> VisualEnrichmentPlan:
        return VisualEnrichmentPlan(
            eligible=False,
            visual_kind=visual_kind,
            asset=None,
            skip_reason=reason,
            pre_degraded=pre_degraded,
            has_context=has_context,
        )

    if not chunk.is_visual:
        return skipped(VisualSkipReason.NOT_VISUAL)

    kind_raw = str(chunk.metadata.get("visual_kind", "")).strip().lower()
    treatment = str(chunk.metadata.get("visual_treatment", "")).strip().lower()
    if (
        kind_raw == VisualKind.DECORATIVE.value
        or treatment == VisualTreatment.SKIP_DECORATIVE.value
    ):
        return skipped(VisualSkipReason.DECORATIVE)

    try:
        visual_kind = VisualKind(kind_raw)
    except ValueError:
        return skipped(VisualSkipReason.UNSUPPORTED_KIND)
    if visual_kind not in VLM_ENRICHABLE_KINDS:
        return skipped(VisualSkipReason.UNSUPPORTED_KIND, visual_kind)

    if _is_already_current(chunk):
        return VisualEnrichmentPlan(
            eligible=False,
            visual_kind=visual_kind,
            skip_reason=VisualSkipReason.ALREADY_CURRENT,
            pre_degraded=pre_degraded,
            has_context=has_context,
            asset=None,
        )

    asset = resolve_visual_asset(chunk)
    if asset is None:
        has_thumbnail = any(_metadata_paths(chunk, field) for field in _THUMBNAIL_ASSET_FIELDS)
        reason = VisualSkipReason.THUMBNAIL_ONLY if has_thumbnail else VisualSkipReason.NO_ASSET
        return VisualEnrichmentPlan(
            eligible=False,
            visual_kind=visual_kind,
            skip_reason=reason,
            asset=None,
            pre_degraded=pre_degraded,
            has_context=has_context,
        )

    return VisualEnrichmentPlan(
        eligible=True,
        visual_kind=visual_kind,
        asset=asset,
        skip_reason=None,
        pre_degraded=pre_degraded,
        has_context=has_context,
    )
