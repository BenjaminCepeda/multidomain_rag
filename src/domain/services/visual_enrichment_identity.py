# Spec anchor: [[spec-contracts-schemas]] §10.12 · [[spec-multimodal-flows]] §8.11
"""Pure identity governance, single-dispatch admission and artifact hygiene planning.

No transport, filesystem writes, MaaS or infrastructure coupling. Derived artifact
cleanup is limited to planning: the application layer performs the bounded unlink.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from src.domain.models.document import ManualChunk
from src.domain.ports.visual_enrichment_cache import VisualEnrichmentCacheKey

ADMISSION_ADMIT = "admit"
ADMISSION_DUPLICATE = "duplicate"
ADMISSION_POLICY_OVERRIDE = "policy_override"
ADMISSION_ACTIONS = frozenset({ADMISSION_ADMIT, ADMISSION_DUPLICATE, ADMISSION_POLICY_OVERRIDE})

_DERIVED_PATH_FIELDS = (
    "vision_path",
    "vision_paths",
    "thumb_path",
    "thumb_paths",
)


@dataclass(frozen=True, slots=True)
class AdmissionDecision:
    """Result of admitting one canonical asset within an active window."""

    action: str
    window_id: str
    run_id: str
    unique_dispatch: bool


@dataclass(frozen=True, slots=True)
class VisualEnrichmentCheckpoint:
    """Immutable record of one atomically committed enrichment window."""

    tenant_id: str
    run_id: str
    window_index: int
    window_count: int
    chunks_persisted: int
    degraded_persisted: int = 0
    accounting: str = "square"


class VisualEnrichmentAdmission:
    """Thread-safe, tenant-isolated single-dispatch ledger scoped to one batch run."""

    def __init__(self, *, run_id: str | None = None) -> None:
        self._run_id = run_id or uuid.uuid4().hex[:12]
        self._window_id = ""
        self._seen_by_window: dict[str, set[VisualEnrichmentCacheKey]] = {}
        self._lock = Lock()

    @property
    def run_id(self) -> str:
        return self._run_id

    def start_window(self, window_id: str) -> None:
        with self._lock:
            self._window_id = window_id
            self._seen_by_window.setdefault(window_id, set())

    def admit(
        self,
        tenant_id: str,
        cache_key: VisualEnrichmentCacheKey,
        *,
        force_reingest: bool = False,
    ) -> AdmissionDecision:
        """Admit a canonical asset once per window; collapse equivalent repeats."""
        if cache_key.tenant_id != tenant_id:
            raise ValueError("cache key tenant mismatch")
        with self._lock:
            seen = self._seen_by_window.setdefault(self._window_id, set())
            if cache_key in seen:
                return AdmissionDecision(ADMISSION_DUPLICATE, self._window_id, self._run_id, False)
            seen.add(cache_key)
            action = ADMISSION_POLICY_OVERRIDE if force_reingest else ADMISSION_ADMIT
            return AdmissionDecision(action, self._window_id, self._run_id, True)

    def dispatch_count(self, window_id: str) -> int:
        with self._lock:
            return len(self._seen_by_window.get(window_id, set()))


def _derived_paths(chunks: Sequence[ManualChunk]) -> set[str]:
    paths: set[str] = set()
    for chunk in chunks:
        for field in _DERIVED_PATH_FIELDS:
            raw = chunk.metadata.get(field)
            if not isinstance(raw, str):
                continue
            paths.update(c.strip() for c in raw.split("|") if c.strip())
    return paths


def plan_artifact_cleanup(
    chunks: Sequence[ManualChunk],
    images_root: str | Path,
    *,
    exclude: Sequence[ManualChunk] = (),
) -> tuple[str, ...]:
    """Plan derived-artifact deletion strictly inside ``images_root`` (never originals)."""
    root = Path(images_root).resolve()
    protected = _derived_paths(exclude)
    planned: set[str] = set()
    for chunk in chunks:
        for field in _DERIVED_PATH_FIELDS:
            raw = chunk.metadata.get(field)
            if not isinstance(raw, str):
                continue
            for candidate in raw.split("|"):
                candidate = candidate.strip()
                if not candidate or candidate in protected:
                    continue
                try:
                    resolved = Path(candidate).resolve()
                    if (
                        resolved.is_relative_to(root)
                        and resolved.is_file()
                        and not resolved.is_symlink()
                    ):
                        planned.add(str(resolved))
                except OSError:
                    continue
    return tuple(sorted(planned))
