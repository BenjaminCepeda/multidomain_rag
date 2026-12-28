# Spec anchor: [[spec-local-environment]] · [[spec-phase3-p3c-contention]]
"""Durable, tenant-partitioned contention diagnostics (P3.C).

Each classified visual-lane event is appended as one JSON line under the
tenant's processed directory and mirrored into an in-memory index used for
snapshots. Reload discards only a trailing partial line from a crash; interior
corrupt records are reported by closed reason. No path, hash or payload is
logged.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from threading import Lock

from src.domain.models.visual_contention import ContentionEvent, ContentionSnapshot
from src.domain.ports.source_purge_invalidation import ITenantRunStatePurger
from src.domain.ports.visual_contention_metrics import (
    IContentionStateReader,
    IVisualLatencyRecorder,
)
from src.domain.services.hierarchical_persistence import validate_identifier
from src.domain.services.visual_contention import InMemoryContentionMetrics
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

DIAGNOSTICS_DIR = "diagnostics"
CONTENTION_FILE = "contention.jsonl"


class FileContentionDiagnostics(
    IVisualLatencyRecorder, IContentionStateReader, ITenantRunStatePurger
):
    """Append-only contention log plus a tenant-partitioned in-memory index."""

    def __init__(self, settings: Settings) -> None:
        self._root = settings.data_root / settings.processed_files_path
        self._memory = InMemoryContentionMetrics()
        self._loaded: set[str] = set()
        self._lock = Lock()

    def _path(self, tenant_id: str) -> Path:
        validate_identifier(tenant_id, field="tenant_id")
        return self._root / tenant_id / DIAGNOSTICS_DIR / CONTENTION_FILE

    def _ensure_loaded(self, tenant_id: str) -> None:
        with self._lock:
            path = self._path(tenant_id)
            if tenant_id in self._loaded:
                if path.is_file():
                    return
                # External deletion of run diagnostics without process restart:
                # discard the cached ledger so stale budget exhaustion cannot leak.
                self._memory.invalidate(tenant_id)
                self._loaded.discard(tenant_id)
                logger.info("CONTENTION_DIAG | action=external_deletion_detected")
            if path.is_file():
                try:
                    lines = path.read_text(encoding="utf-8").splitlines()
                except OSError as exc:
                    logger.error(
                        "CONTENTION_DIAG | action=read_failed | error_type=%s",
                        type(exc).__name__,
                    )
                    lines = []
                for index, line in enumerate(lines):
                    if not line.strip():
                        continue
                    try:
                        raw = json.loads(line)
                        if not isinstance(raw, Mapping):
                            raise ValueError("record must be an object")
                        event = ContentionEvent.from_mapping(raw)
                    except ValueError:
                        action = (
                            "tail_discarded"
                            if index == len(lines) - 1
                            else "corrupt_record_discarded"
                        )
                        logger.warning("CONTENTION_DIAG | action=%s", action)
                        continue
                    self._memory.record(tenant_id, event)
            self._loaded.add(tenant_id)

    def record(self, tenant_id: str, event: ContentionEvent) -> None:
        self._ensure_loaded(tenant_id)
        self._memory.record(tenant_id, event)
        path = self._path(tenant_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(event.to_mapping(), sort_keys=True).encode("utf-8") + b"\n"
        descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            os.write(descriptor, payload)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def snapshot(self, tenant_id: str) -> ContentionSnapshot:
        self._ensure_loaded(tenant_id)
        return self._memory.snapshot(tenant_id)

    def purge_tenant_runs(self, tenant_id: str) -> None:
        """Delete this tenant's durable diagnostics and reset its in-memory index."""
        validate_identifier(tenant_id, field="tenant_id")
        diagnostics_dir = self._root / tenant_id / DIAGNOSTICS_DIR
        with self._lock:
            if diagnostics_dir.is_dir():
                shutil.rmtree(diagnostics_dir)
            self._memory.invalidate(tenant_id)
            self._loaded.discard(tenant_id)
        logger.info(
            "PURGE_INVALIDATION | action=purge_tenant_runs | component=contention_diagnostics "
            "| status=ok | tenant_id=%s",
            tenant_id,
        )
