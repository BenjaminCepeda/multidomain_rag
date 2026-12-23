# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3a-persistence]]
"""Segregated ports for hierarchical ingestion persistence.

Ingestion writes the manifest and registers checkpoints, resumption only reads
integrity and committed units, and query depends on none of these operations.
"""

from abc import ABC, abstractmethod

from src.domain.services.hierarchical_persistence import (
    IngestionRunManifest,
    IntegrityReport,
    ManifestHeader,
    SubBatchRecord,
)


class IManifestLifecycle(ABC):
    """Write-side lifecycle of one run manifest (ingestion only)."""

    @abstractmethod
    def load(self, tenant_id: str, run_id: str) -> IngestionRunManifest | None: ...

    @abstractmethod
    def save_header(self, header: ManifestHeader) -> None: ...

    @abstractmethod
    def append_record(self, record: SubBatchRecord) -> None: ...

    @abstractmethod
    def close_run(self, tenant_id: str, run_id: str, state: str) -> None: ...


class ICheckpointRegistry(ABC):
    """Durable registry of committed sub-batch checkpoints."""

    @abstractmethod
    def register(self, record: SubBatchRecord) -> None: ...

    @abstractmethod
    def last_committed(self, tenant_id: str, run_id: str) -> SubBatchRecord | None: ...


class IManifestIntegrityVerifier(ABC):
    """Read-only integrity verification used by resumption."""

    @abstractmethod
    def verify(self, manifest: IngestionRunManifest) -> IntegrityReport: ...
