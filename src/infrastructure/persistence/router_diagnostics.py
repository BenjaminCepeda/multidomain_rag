# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12
"""Durable, tenant-partitioned append-only log for router diagnostic evidence."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from threading import Lock

from src.domain.models.router_diagnostics import (
    RouterTurnEvidence,
    evidence_from_mapping,
    evidence_to_mapping,
)
from src.domain.ports.router_diagnostics import IRouterEvidenceReader, IRouterEvidenceRecorder
from src.domain.services.hierarchical_persistence import validate_identifier
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

EVIDENCE_DIR = "router_diagnostics"
EVIDENCE_FILE = "turns.jsonl"


class FileRouterEvidenceStore(IRouterEvidenceRecorder, IRouterEvidenceReader):
    """Append-only JSONL store with fsync and strict tenant isolation."""

    def __init__(self, settings: Settings) -> None:
        self._root = settings.data_root / settings.processed_files_path
        self._lock = Lock()

    def path(self, tenant_id: str) -> Path:
        validate_identifier(tenant_id, field="tenant_id")
        return self._root / tenant_id / EVIDENCE_DIR / EVIDENCE_FILE

    def record(self, evidence: RouterTurnEvidence) -> None:
        path = self.path(evidence.tenant_id)
        payload = (
            json.dumps(evidence_to_mapping(evidence), sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
            try:
                os.write(descriptor, payload)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def read(self, tenant_id: str, *, turn_id: str | None = None) -> tuple[RouterTurnEvidence, ...]:
        path = self.path(tenant_id)
        with self._lock:
            if not path.is_file():
                return ()
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                logger.error(
                    "ROUTER_EVIDENCE | action=read_failed | error_type=%s",
                    type(exc).__name__,
                )
                return ()
        records: list[RouterTurnEvidence] = []
        for raw in lines:
            if not raw.strip():
                continue
            try:
                evidence = evidence_from_mapping(json.loads(raw))
            except (OSError, ValueError, TypeError):
                logger.warning("ROUTER_EVIDENCE | action=corrupt_record_discarded")
                continue
            if evidence.tenant_id != tenant_id:
                logger.warning("ROUTER_EVIDENCE | action=tenant_mismatch_discarded")
                continue
            if turn_id is None or evidence.turn_id == turn_id:
                records.append(evidence)
        return tuple(records)
