# Spec anchor: [[spec-local-environment]] · [[spec-phase3-p3a-persistence]]
"""Durable, tenant-partitioned manifest storage for reentrant ingestion.

Headers and terminal markers are written atomically (temporary file, fsync,
replace, directory fsync). Sub-batch records are appended with a single
``O_APPEND`` write plus fsync, so a crash can only leave a trailing partial
line, which is discarded on reload. No path or hash is ever logged.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from threading import Lock

from src.domain.exceptions.core_errors import PersistenceIntegrityError
from src.domain.ports.ingestion_manifest import (
    ICheckpointRegistry,
    IManifestIntegrityVerifier,
    IManifestLifecycle,
)
from src.domain.ports.source_purge_invalidation import ITenantRunStatePurger
from src.domain.services.hierarchical_persistence import (
    RUN_TERMINAL_STATES,
    IngestionRunManifest,
    IntegrityReport,
    ManifestHeader,
    SubBatchRecord,
    validate_identifier,
    verify_manifest,
)
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

HEADER_FILE = "header.json"
EVENTS_FILE = "events.jsonl"
TERMINAL_FILE = "terminal.json"


def _atomic_write(path: Path, payload: bytes) -> None:
    """Durably replace ``path`` with ``payload`` (never visible half-written)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _append_durably(path: Path, payload: bytes) -> None:
    """Append one record with a single write and fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(descriptor, payload)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class FileManifestStore(IManifestLifecycle, ITenantRunStatePurger):
    """File-backed hierarchical manifest under ``data_root/processed_files_path``."""

    def __init__(self, settings: Settings) -> None:
        self._root = settings.data_root / settings.processed_files_path
        self._lock = Lock()

    def _run_dir(self, tenant_id: str, run_id: str) -> Path:
        validate_identifier(tenant_id, field="tenant_id")
        validate_identifier(run_id, field="run_id")
        return self._root / tenant_id / "runs" / run_id

    def purge_tenant_runs(self, tenant_id: str) -> None:
        """Delete only this tenant's durable run manifests and checkpoints (Adenda E)."""
        validate_identifier(tenant_id, field="tenant_id")
        runs_dir = self._root / tenant_id / "runs"
        with self._lock:
            if runs_dir.is_dir():
                shutil.rmtree(runs_dir)
        logger.info(
            "PURGE_INVALIDATION | action=purge_tenant_runs | component=manifest_store "
            "| status=ok | tenant_id=%s",
            tenant_id,
        )

    def events_path(self, tenant_id: str, run_id: str) -> Path:
        """Durable append-only event log for one run."""
        return self._run_dir(tenant_id, run_id) / EVENTS_FILE

    def load(self, tenant_id: str, run_id: str) -> IngestionRunManifest | None:
        run_dir = self._run_dir(tenant_id, run_id)
        header_path = run_dir / HEADER_FILE
        if not header_path.is_file():
            return None
        try:
            raw = json.loads(header_path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                raise ValueError("header must be an object")
            header = ManifestHeader.from_mapping(raw)
        except (OSError, ValueError) as exc:
            logger.error(
                "INGEST_MANIFEST | action=header_unreadable | error_type=%s", type(exc).__name__
            )
            raise PersistenceIntegrityError("Manifiesto de ingesta ilegible.") from exc
        if header.tenant_id != tenant_id or header.run_id != run_id:
            logger.error("INGEST_MANIFEST | action=identity_mismatch | reason=tenant_or_run")
            raise PersistenceIntegrityError("Identidad de manifiesto incoherente.")

        records: list[SubBatchRecord] = []
        corrupt = 0
        events_path = run_dir / EVENTS_FILE
        if events_path.is_file():
            try:
                lines = events_path.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                logger.error(
                    "INGEST_MANIFEST | action=events_unreadable | error_type=%s",
                    type(exc).__name__,
                )
                raise PersistenceIntegrityError("Registro de sub-lotes ilegible.") from exc
            for index, line in enumerate(lines):
                if not line.strip():
                    continue
                try:
                    event_raw = json.loads(line)
                    if not isinstance(event_raw, Mapping):
                        raise ValueError("event must be an object")
                    records.append(SubBatchRecord.from_mapping(event_raw))
                except ValueError:
                    if index == len(lines) - 1:
                        logger.warning("INGEST_MANIFEST | action=tail_discarded | reason=partial")
                        continue
                    corrupt += 1

        terminal_state: str | None = None
        terminal_path = run_dir / TERMINAL_FILE
        if terminal_path.is_file():
            try:
                terminal_raw = json.loads(terminal_path.read_text(encoding="utf-8"))
                if not isinstance(terminal_raw, Mapping):
                    raise ValueError("terminal must be an object")
                state = terminal_raw.get("state")
                if isinstance(state, str) and state in RUN_TERMINAL_STATES:
                    terminal_state = state
                else:
                    corrupt += 1
            except (OSError, ValueError):
                corrupt += 1

        return IngestionRunManifest(
            header=header,
            records=tuple(records),
            terminal_state=terminal_state,
            corrupt_records=corrupt,
        )

    def save_header(self, header: ManifestHeader) -> None:
        run_dir = self._run_dir(header.tenant_id, header.run_id)
        header_path = run_dir / HEADER_FILE
        payload = json.dumps(header.to_mapping(), sort_keys=True).encode("utf-8")
        with self._lock:
            if header_path.is_file():
                existing = self.load(header.tenant_id, header.run_id)
                if existing is not None and existing.header == header:
                    return
                logger.error("INGEST_MANIFEST | action=header_conflict | reason=identity")
                raise PersistenceIntegrityError("Cabecera de manifiesto en conflicto.")
            _atomic_write(header_path, payload)
        logger.info("INGEST_MANIFEST | action=header_saved | generation=%d", header.generation)

    def append_record(self, record: SubBatchRecord) -> None:
        """Durably append one sub-batch event (idempotent by identity replay)."""
        events_path = self.events_path(record.identity.tenant_id, record.identity.run_id)
        payload = json.dumps(record.to_mapping(), sort_keys=True).encode("utf-8") + b"\n"
        with self._lock:
            _append_durably(events_path, payload)

    def close_run(self, tenant_id: str, run_id: str, state: str) -> None:
        if state not in RUN_TERMINAL_STATES:
            raise ValueError("unknown terminal state")
        run_dir = self._run_dir(tenant_id, run_id)
        terminal_path = run_dir / TERMINAL_FILE
        payload = json.dumps({"state": state}, sort_keys=True).encode("utf-8")
        with self._lock:
            if terminal_path.is_file():
                try:
                    existing = json.loads(terminal_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    existing = None
                if isinstance(existing, Mapping) and existing.get("state") == state:
                    return
                logger.error("INGEST_MANIFEST | action=terminal_conflict | reason=state")
                raise PersistenceIntegrityError("Estado terminal de manifiesto en conflicto.")
            _atomic_write(terminal_path, payload)
        logger.info("INGEST_MANIFEST | action=closed | state=%s", state)


class FileCheckpointRegistry(ICheckpointRegistry):
    """Checkpoint registration backed by the same durable manifest log."""

    def __init__(self, store: FileManifestStore) -> None:
        self._store = store

    def register(self, record: SubBatchRecord) -> None:
        self._store.append_record(record)

    def last_committed(self, tenant_id: str, run_id: str) -> SubBatchRecord | None:
        manifest = self._store.load(tenant_id, run_id)
        if manifest is None:
            return None
        committed = [record for record in manifest.latest_records() if record.trusted]
        return committed[-1] if committed else None


class ManifestIntegrityVerifier(IManifestIntegrityVerifier):
    """Port adapter over the pure domain verifier."""

    def verify(self, manifest: IngestionRunManifest) -> IntegrityReport:
        return verify_manifest(manifest)
