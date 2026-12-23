# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3d-template-logo]]
"""Pure template-logo recurrence filtering for the visual evidence gallery.

Groups assets by tenant, document and normalized identity, measures distinct
page coverage over the document page count, and only excludes a group when a
template signal is corroborated. No filesystem, transport or MaaS coupling.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

DISCARD_TEMPLATE_RATIO = "template_ratio"
DISCARD_DECORATIVE = "decorative"
DISCARD_DEDUPLICATED = "deduplicated"
DISCARD_TENANT_MISMATCH = "tenant_mismatch"
DISCARD_REASONS = frozenset(
    {DISCARD_TEMPLATE_RATIO, DISCARD_DECORATIVE, DISCARD_DEDUPLICATED, DISCARD_TENANT_MISMATCH}
)

_HEADER_FOOTER_BAND = 0.12
_IDENTITY_TERMS = frozenset(
    {
        "portada",
        "cubierta",
        "caratula",
        "autor",
        "autoria",
        "institucion",
        "institucional",
        "universidad",
        "facultad",
        "escuela",
        "escudo",
        "logo",
        "identidad",
        "marca",
        "sello",
    }
)


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    return without_marks.casefold()


def query_targets_identity(user_input: str) -> bool:
    """Return whether the query explicitly targets cover, authorship or identity."""
    tokens = set(re.findall(r"[a-z0-9]+", _normalize(user_input)))
    return bool(tokens & _IDENTITY_TERMS)


@dataclass(frozen=True, slots=True)
class VisualAssetOccurrence:
    """One resolved visual asset occurrence with template-relevant metadata."""

    tenant_id: str
    document_key: str
    asset_digest: str
    image_path: str
    thumbnail_path: str
    vision_path: str | None
    page: int
    document_pages: int
    visual_kind: str
    visual_treatment: str
    width: int
    height: int
    page_height: float = 0.0
    image_top: float = 0.0
    image_bottom: float = 0.0
    score: float = 0.0
    image_title: str = ""
    document_title: str = ""

    def __post_init__(self) -> None:
        if (
            not self.tenant_id
            or not self.document_key
            or not (self.asset_digest or self.image_path)
        ):
            raise ValueError("occurrence requires tenant, document and identity")
        if self.page < 1 or self.document_pages < 0:
            raise ValueError("invalid page or document page count")
        if (
            min(self.width, self.height) < 0
            or min(self.page_height, self.image_top, self.image_bottom) < 0
        ):
            raise ValueError("negative occurrence dimension")
        if self.image_bottom and self.image_top and self.image_bottom < self.image_top:
            raise ValueError("image bounds are inverted")

    @property
    def identity(self) -> str:
        return self.asset_digest or self.image_path

    @property
    def analysis_path(self) -> str:
        return self.vision_path or self.image_path

    @property
    def is_decorative(self) -> bool:
        return (
            self.visual_kind.strip().lower() == "decorative"
            or self.visual_treatment.strip().lower() == "skip_decorative"
        )

    @property
    def is_header_footer_band(self) -> bool:
        if self.page_height <= 0:
            return False
        near_top = 0 < self.image_top <= _HEADER_FOOTER_BAND * self.page_height
        near_bottom = self.image_bottom >= (1.0 - _HEADER_FOOTER_BAND) * self.page_height
        return near_top or near_bottom

    def has_small_scale(self, threshold_px: int) -> bool:
        smallest = min(self.width, self.height)
        return 0 < smallest <= threshold_px


@dataclass(frozen=True, slots=True)
class TemplateFilterConfig:
    """Environment-driven bounds of the recurrence rule."""

    page_ratio: float = 0.5
    min_distinct_pages: int = 3
    small_scale_px: int = 96
    enabled: bool = True

    def __post_init__(self) -> None:
        if not 0.0 < self.page_ratio <= 1.0:
            raise ValueError("page ratio must be in (0, 1]")
        if self.min_distinct_pages < 1:
            raise ValueError("minimum distinct pages must be >= 1")
        if self.small_scale_px < 1:
            raise ValueError("small scale threshold must be >= 1")


@dataclass(frozen=True, slots=True)
class VisualGalleryPlan:
    """Closed outcome of template filtering and final gallery deduplication."""

    kept: tuple[VisualAssetOccurrence, ...] = ()
    discarded_template_ratio: int = 0
    discarded_decorative: int = 0
    discarded_deduplicated: int = 0
    discarded_tenant: int = 0
    groups: int = 0
    template_groups: int = 0
    pages_unknown: int = 0
    intent_exception: bool = False

    @property
    def discarded_total(self) -> int:
        return (
            self.discarded_template_ratio
            + self.discarded_decorative
            + self.discarded_deduplicated
            + self.discarded_tenant
        )

    def discard_counts(self) -> dict[str, int]:
        return {
            DISCARD_TEMPLATE_RATIO: self.discarded_template_ratio,
            DISCARD_DECORATIVE: self.discarded_decorative,
            DISCARD_DEDUPLICATED: self.discarded_deduplicated,
            DISCARD_TENANT_MISMATCH: self.discarded_tenant,
        }


def _group_key(occurrence: VisualAssetOccurrence) -> tuple[str, str, str]:
    return (occurrence.tenant_id, occurrence.document_key, occurrence.identity)


def plan_visual_gallery(
    occurrences: Sequence[VisualAssetOccurrence],
    config: TemplateFilterConfig,
    *,
    intent_exception: bool = False,
    current_tenant: str | None = None,
) -> VisualGalleryPlan:
    """Filter template candidates, keep reused analytic figures and deduplicate."""
    discarded_tenant = 0
    candidates: list[VisualAssetOccurrence] = []
    for occurrence in occurrences:
        if current_tenant is not None and occurrence.tenant_id != current_tenant:
            discarded_tenant += 1
            continue
        candidates.append(occurrence)

    grouped: dict[tuple[str, str, str], list[VisualAssetOccurrence]] = {}
    for occurrence in candidates:
        grouped.setdefault(_group_key(occurrence), []).append(occurrence)

    kept: list[VisualAssetOccurrence] = []
    discarded_template = 0
    discarded_decorative = 0
    template_groups = 0
    pages_unknown = 0
    for group in grouped.values():
        distinct_pages = {occurrence.page for occurrence in group if occurrence.page > 0}
        document_pages = max(occurrence.document_pages for occurrence in group)
        if document_pages <= 0:
            pages_unknown += 1
            kept.extend(group)
            continue
        ratio = len(distinct_pages) / document_pages
        candidate = (
            config.enabled
            and len(distinct_pages) >= config.min_distinct_pages
            and ratio >= config.page_ratio
        )
        corroborated = any(
            occurrence.is_decorative
            or occurrence.is_header_footer_band
            or occurrence.has_small_scale(config.small_scale_px)
            for occurrence in group
        )
        if candidate and corroborated and not intent_exception:
            template_groups += 1
            if all(occurrence.is_decorative for occurrence in group):
                discarded_decorative += len(group)
            else:
                discarded_template += len(group)
            continue
        kept.extend(group)

    seen: set[str] = set()
    deduplicated: list[VisualAssetOccurrence] = []
    discarded_deduplicated = 0
    for occurrence in kept:
        path = occurrence.analysis_path
        if path in seen:
            discarded_deduplicated += 1
            continue
        seen.add(path)
        deduplicated.append(occurrence)

    return VisualGalleryPlan(
        kept=tuple(deduplicated),
        discarded_template_ratio=discarded_template,
        discarded_decorative=discarded_decorative,
        discarded_deduplicated=discarded_deduplicated,
        discarded_tenant=discarded_tenant,
        groups=len(grouped),
        template_groups=template_groups,
        pages_unknown=pages_unknown,
        intent_exception=intent_exception,
    )
