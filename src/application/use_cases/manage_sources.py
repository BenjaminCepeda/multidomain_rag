# Spec anchor: [[spec-multimodal-flows]] · [[spec-technical-debt]]
# Spec anchor: [[spec-phase4-a-ingest-integrity]] §13 (Adenda E)
# src/application/use_cases/manage_sources.py
"""Cascade purge of indexed sources and their physical artifacts.

Vector state is always updated first; physical artifacts (original documents and
extracted visual assets) are then removed on a best-effort basis. Every file
operation is isolated so that a single locked or missing entry cannot abort the
whole cleanup, which keeps the cascade resilient on Windows and POSIX alike.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Sequence
from pathlib import Path

from src.domain.ports.source_purge_invalidation import (
    IRuntimeStateInvalidator,
    ITenantRunStatePurger,
)
from src.domain.ports.vector_repository import IVectorRepository
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)


class ManageSourcesUseCase:
    """Use case for listing and deleting ingested sources with artifact cleanup."""

    def __init__(
        self,
        repository: IVectorRepository,
        settings: Settings,
        *,
        run_state_purgers: Sequence[ITenantRunStatePurger] = (),
        runtime_invalidators: Sequence[IRuntimeStateInvalidator] = (),
    ) -> None:
        self._repository = repository
        self._settings = settings
        self._run_state_purgers = tuple(run_state_purgers)
        self._runtime_invalidators = tuple(runtime_invalidators)

    def list_sources(self) -> list[str]:
        return self._repository.list_sources()

    def delete_source(self, source: str) -> None:
        self._repository.delete_by_source(source)
        logger.info("SOURCE_DELETE | action=vectors_deleted")

        resolved = self._resolve_source_path(source)
        if resolved is None:
            logger.warning("SOURCE_DELETE | action=skipped | reason=path_out_of_scope")
            return
        self._unlink_file(resolved, event="SOURCE_DELETE")

    def clear_all(self) -> None:
        sources = self._repository.list_sources()
        logger.info("PHYSICAL_CLEAR_ALL | action=started | sources=%d", len(sources))

        self._repository.clear()
        logger.info("PHYSICAL_CLEAR_ALL | action=vectors_cleared | sources=%d", len(sources))

        for source in sources:
            resolved = self._resolve_source_path(source)
            if resolved is None:
                logger.warning("PHYSICAL_CLEAR_ALL | action=skipped | reason=path_out_of_scope")
                continue
            self._unlink_file(resolved, event="PHYSICAL_CLEAR_ALL")

        self._purge_extracted_images()
        self._invalidate_runtime_state()
        logger.info("PHYSICAL_CLEAR_ALL | action=completed | sources=%d", len(sources))

    def _invalidate_runtime_state(self) -> None:
        """Invalidate durable run state and in-memory adapters, isolating each failure."""
        tenant_id = self._settings.tenant_id
        total = 0
        failures = 0
        for purger in self._run_state_purgers:
            total += 1
            component = type(purger).__name__
            try:
                purger.purge_tenant_runs(tenant_id)
            except Exception as exc:
                failures += 1
                logger.warning(
                    "PURGE_INVALIDATION | action=invalidate | component=%s | status=failed "
                    "| tenant_id=%s | error_type=%s",
                    component,
                    tenant_id,
                    type(exc).__name__,
                )
            else:
                logger.info(
                    "PURGE_INVALIDATION | action=invalidate | component=%s | status=ok "
                    "| tenant_id=%s",
                    component,
                    tenant_id,
                )
        for invalidator in self._runtime_invalidators:
            total += 1
            component = type(invalidator).__name__
            try:
                invalidator.invalidate_runtime_state(tenant_id)
            except Exception as exc:
                failures += 1
                logger.warning(
                    "PURGE_INVALIDATION | action=invalidate | component=%s | status=failed "
                    "| tenant_id=%s | error_type=%s",
                    component,
                    tenant_id,
                    type(exc).__name__,
                )
            else:
                logger.info(
                    "PURGE_INVALIDATION | action=invalidate | component=%s | status=ok "
                    "| tenant_id=%s",
                    component,
                    tenant_id,
                )
        logger.info(
            "PURGE_INVALIDATION | action=clear_all | status=completed "
            "| components=%d | failures=%d",
            total,
            failures,
        )

    def _resolve_source_path(self, source: str) -> Path | None:
        """Map a stored source reference to a path inside the configured data root.

        Relative references are reduced to their basename (path-traversal guard);
        absolute references are accepted only when they live under the data root.
        """
        candidate = Path(source)
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            if not candidate.name:
                return None
            resolved = (self._settings.raw_files_dir / candidate.name).resolve()

        data_root = self._settings.data_root.resolve()
        if not resolved.is_relative_to(data_root):
            return None
        return resolved

    @staticmethod
    def _unlink_file(path: Path, event: str) -> None:
        try:
            if not path.exists():
                logger.warning("%s | action=skipped | reason=not_found", event)
                return
            if not path.is_file():
                logger.warning("%s | action=skipped | reason=not_a_file", event)
                return
            path.unlink()
            logger.info("%s | action=deleted", event)
        except OSError as exc:
            logger.warning(
                "%s | action=failed | error_type=%s",
                event,
                type(exc).__name__,
            )

    def _purge_extracted_images(self) -> None:
        images_dir = self._settings.extracted_images_dir
        if not images_dir.is_dir():
            logger.warning("EXTRACTED_IMAGES_PURGE | action=skipped | reason=not_found")
            return

        try:
            entries = list(images_dir.iterdir())
        except OSError as exc:
            logger.warning(
                "EXTRACTED_IMAGES_PURGE | action=failed | error_type=%s",
                type(exc).__name__,
            )
            return

        deleted = 0
        for entry in entries:
            try:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
                deleted += 1
                logger.info("EXTRACTED_IMAGES_PURGE | action=deleted")
            except OSError as exc:
                logger.warning(
                    "EXTRACTED_IMAGES_PURGE | action=failed | error_type=%s",
                    type(exc).__name__,
                )

        logger.info(
            "EXTRACTED_IMAGES_PURGE | action=completed | deleted=%d",
            deleted,
        )
