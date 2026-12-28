# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12/§13 (Adenda D v2)
"""Append-only, fsync'd, tenant-partitioned Zero-Log router evidence store."""

from __future__ import annotations

import json
import os
from pathlib import Path

from src.domain.models.router_diagnostics import RouterTurnEvidence
from src.domain.ports.router_diagnostics import (
    IRouterEvidenceReader,
    IRouterEvidenceRecorder,
)
from src.domain.services.hierarchical_persistence import validate_identifier
from src.infrastructure.config.settings import Settings


class FileRouterEvidenceStore(IRouterEvidenceRecorder, IRouterEvidenceReader):
    """One JSONL file per tenant; malformed or cross-tenant lines are discarded."""

    def __init__(self, settings: Settings) -> None:
        self._root = Path(settings.data_files_path).resolve() / "router_evidence"

    @staticmethod
    def _checked_tenant(tenant_id: str) -> str:
        validate_identifier(tenant_id, field="tenant_id")
        return tenant_id

    def path(self, tenant_id: str) -> Path:
        return self._root / f"{self._checked_tenant(tenant_id)}.jsonl"

    def record(self, evidence: RouterTurnEvidence) -> None:
        path = self.path(evidence.tenant_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(evidence.to_mapping(), sort_keys=True, separators=(",", ":")) + "\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    def read(self, tenant_id: str, *, turn_id: str | None = None) -> tuple[RouterTurnEvidence, ...]:
        path = self.path(tenant_id)
        if not path.is_file():
            return ()
        found: list[RouterTurnEvidence] = []
        with path.open("r", encoding="utf-8") as handle:
            for raw in handle:
                try:
                    parsed = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                evidence = RouterTurnEvidence.from_mapping(parsed, tenant_id=tenant_id)
                if evidence is None:
                    continue
                if turn_id is not None and evidence.turn_id != turn_id:
                    continue
                found.append(evidence)
        return tuple(found)
