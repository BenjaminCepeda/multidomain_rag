# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3a-persistence]]
# Spec anchor: [[spec-phase4-a-ingest-integrity]]
"""Pure hierarchical persistence invariants for reentrant ingestion.

The model is a hierarchy of run header, window records and sub-batch units.
Every record carries a content digest and a closed-state ledger so accounting
can be squared per persisted unit without transport, filesystem or MaaS
coupling. Serialization stays here so infrastructure only moves bytes.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

# --- Closed taxonomies -------------------------------------------------
MATURITY_PLAIN = "plain"
MATURITY_ENRICHED = "enriched"
MATURITY_REUSED = "reused"
MATURITY_DEGRADED = "degraded"
MATURITY_DEFERRED = "deferred"
MATURITY_PENDING = "pending"
MATURITY_ORDER = (
    MATURITY_PLAIN,
    MATURITY_ENRICHED,
    MATURITY_REUSED,
    MATURITY_DEFERRED,
    MATURITY_DEGRADED,
    MATURITY_PENDING,
)
MATURITY_STATES = frozenset(MATURITY_ORDER)

COMMIT_STAGED = "staged"
COMMIT_COMMITTED = "committed"
COMMIT_FAILED = "failed"
COMMIT_QUARANTINED = "quarantined"
COMMIT_STATES = frozenset({COMMIT_STAGED, COMMIT_COMMITTED, COMMIT_FAILED, COMMIT_QUARANTINED})

WINDOW_OPEN = "open"
WINDOW_COMMITTED = "committed"
WINDOW_PARTIAL = "partial"
WINDOW_QUARANTINED = "quarantined"
WINDOW_STATES = frozenset({WINDOW_OPEN, WINDOW_COMMITTED, WINDOW_PARTIAL, WINDOW_QUARANTINED})

RUN_OPEN = "open"
RUN_COMPLETED = "completed"
RUN_ABORTED = "aborted"
RUN_QUARANTINED = "quarantined"
RUN_TERMINAL_STATES = frozenset({RUN_COMPLETED, RUN_ABORTED, RUN_QUARANTINED})

INTEGRITY_OK = "ok"
INTEGRITY_ACCOUNTING_MISMATCH = "accounting_mismatch"
INTEGRITY_IDENTITY_MISMATCH = "identity_mismatch"
INTEGRITY_TENANT_MISMATCH = "tenant_mismatch"
INTEGRITY_DIGEST_MISMATCH = "digest_mismatch"
INTEGRITY_DUPLICATE_UNIT = "duplicate_unit"
INTEGRITY_CORRUPT_RECORD = "corrupt_record"
INTEGRITY_REASON_ORDER = (
    INTEGRITY_ACCOUNTING_MISMATCH,
    INTEGRITY_IDENTITY_MISMATCH,
    INTEGRITY_TENANT_MISMATCH,
    INTEGRITY_DIGEST_MISMATCH,
    INTEGRITY_DUPLICATE_UNIT,
    INTEGRITY_CORRUPT_RECORD,
)

_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MANIFEST_NAMESPACE = uuid.UUID("8f14e45f-ceea-467f-a8b1-2d0a6e1c9b7d")


# --- Identity ----------------------------------------------------------
def validate_identifier(value: str, *, field: str) -> str:
    """Reject identifiers that could escape a tenant or run directory."""
    if not isinstance(value, str) or not _SAFE_IDENTIFIER.fullmatch(value) or ".." in value:
        raise ValueError(f"invalid {field}")
    return value


def build_run_id(
    tenant_id: str,
    file_hashes: Iterable[str],
    *,
    policy_version: str,
    transform_version: str,
) -> str:
    """Derive a deterministic, opaque run identity from content and policy."""
    validate_identifier(tenant_id, field="tenant_id")
    material = "\n".join([tenant_id, policy_version, transform_version, *sorted(file_hashes)])
    return uuid.uuid5(_MANIFEST_NAMESPACE, material).hex[:12]


def compute_source_digest(file_hashes: Iterable[str]) -> str:
    """Opaque digest of the source content set (never logged)."""
    material = "\n".join(sorted(file_hashes))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


# --- Maturity ledger ---------------------------------------------------
@dataclass(frozen=True, slots=True)
class VisualMaturityLedger:
    """Closed visual maturity counts for one persisted unit group."""

    plain: int = 0
    enriched: int = 0
    reused: int = 0
    deferred: int = 0
    degraded: int = 0
    pending: int = 0

    def __post_init__(self) -> None:
        for state in MATURITY_ORDER:
            if getattr(self, state) < 0:
                raise ValueError(f"negative maturity count: {state}")

    @property
    def total(self) -> int:
        return (
            self.plain + self.enriched + self.reused + self.deferred + self.degraded + self.pending
        )

    def is_square(self, requested: int) -> bool:
        return requested >= 0 and self.total == requested

    def plus(self, other: VisualMaturityLedger) -> VisualMaturityLedger:
        return VisualMaturityLedger(
            plain=self.plain + other.plain,
            enriched=self.enriched + other.enriched,
            reused=self.reused + other.reused,
            deferred=self.deferred + other.deferred,
            degraded=self.degraded + other.degraded,
            pending=self.pending + other.pending,
        )

    @classmethod
    def from_mapping(cls, counts: Mapping[str, int]) -> VisualMaturityLedger:
        unknown = set(counts) - MATURITY_STATES
        if unknown:
            raise ValueError("unknown maturity state")
        return cls(
            plain=int(counts.get(MATURITY_PLAIN, 0)),
            enriched=int(counts.get(MATURITY_ENRICHED, 0)),
            reused=int(counts.get(MATURITY_REUSED, 0)),
            deferred=int(counts.get(MATURITY_DEFERRED, 0)),
            degraded=int(counts.get(MATURITY_DEGRADED, 0)),
            pending=int(counts.get(MATURITY_PENDING, 0)),
        )

    def to_mapping(self) -> dict[str, int]:
        return {state: int(getattr(self, state)) for state in MATURITY_ORDER}


# --- Hierarchical records ---------------------------------------------
def _identity_sort_key(identity: SubBatchIdentity) -> tuple[int, int, int]:
    return (identity.window_index, identity.attempt, identity.sub_batch_index)


@dataclass(frozen=True, slots=True)
class SubBatchIdentity:
    """Content-scoped identity of one sub-batch inside a window attempt."""

    tenant_id: str
    run_id: str
    window_index: int
    attempt: int = 0
    sub_batch_index: int = 0

    def __post_init__(self) -> None:
        validate_identifier(self.tenant_id, field="tenant_id")
        validate_identifier(self.run_id, field="run_id")
        if self.window_index < 0 or self.attempt < 0 or self.sub_batch_index < 0:
            raise ValueError("negative sub-batch index")

    def to_mapping(self) -> dict[str, object]:
        return {
            "tenant_id": self.tenant_id,
            "run_id": self.run_id,
            "window_index": self.window_index,
            "attempt": self.attempt,
            "sub_batch_index": self.sub_batch_index,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> SubBatchIdentity:
        return cls(
            tenant_id=_as_str(raw, "tenant_id"),
            run_id=_as_str(raw, "run_id"),
            window_index=_as_int(raw, "window_index"),
            attempt=_as_int(raw, "attempt"),
            sub_batch_index=_as_int(raw, "sub_batch_index"),
        )


def _as_str(raw: Mapping[str, object], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str):
        raise ValueError(f"missing or invalid {key}")
    return value


def _as_int(raw: Mapping[str, object], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"missing or invalid {key}")
    return value


def _as_int_mapping(raw: object, key: str) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"missing or invalid {key}")
    parsed: dict[str, int] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"invalid {key} entry")
        parsed[name] = value
    return parsed


@dataclass(frozen=True, slots=True)
class SubBatchRecord:
    """Durable state of one sub-batch: units, maturity, commitment and digest."""

    identity: SubBatchIdentity
    chunk_ids: tuple[str, ...]
    persisted: int
    maturity: VisualMaturityLedger
    state: str = COMMIT_COMMITTED
    retry_of: int | None = None
    digest: str = ""

    def __post_init__(self) -> None:
        if self.state not in COMMIT_STATES:
            raise ValueError("unknown commit state")
        if len(set(self.chunk_ids)) != len(self.chunk_ids):
            raise ValueError("duplicate chunk id in sub-batch")
        if self.persisted < 0 or self.persisted > len(self.chunk_ids):
            raise ValueError("persisted units out of range")
        if self.retry_of is not None and (
            self.retry_of < 0 or self.retry_of >= self.identity.sub_batch_index
        ):
            raise ValueError("retry target must precede the retried sub-batch")

    @property
    def requested(self) -> int:
        return len(self.chunk_ids)

    @property
    def quarantined(self) -> int:
        return self.maturity.degraded

    @property
    def failed(self) -> int:
        return max(0, self.requested - self.persisted - self.quarantined)

    @property
    def pending(self) -> int:
        return self.maturity.pending

    @property
    def is_square(self) -> bool:
        return (
            self.maturity.is_square(self.requested)
            and self.persisted
            == (
                self.maturity.enriched
                + self.maturity.reused
                + self.maturity.plain
                + self.maturity.deferred
            )
            and self.quarantined == self.maturity.degraded
            and self.failed == self.maturity.pending
        )

    @property
    def trusted(self) -> bool:
        return self.state == COMMIT_COMMITTED and self.is_square and self.pending == 0

    @classmethod
    def create(
        cls,
        *,
        identity: SubBatchIdentity,
        chunk_ids: Sequence[str],
        persisted: int,
        maturity: VisualMaturityLedger,
        state: str = COMMIT_COMMITTED,
        retry_of: int | None = None,
    ) -> SubBatchRecord:
        record = cls(
            identity=identity,
            chunk_ids=tuple(chunk_ids),
            persisted=persisted,
            maturity=maturity,
            state=state,
            retry_of=retry_of,
        )
        return replace(record, digest=compute_record_digest(record))

    def to_mapping(self) -> dict[str, object]:
        return {
            "identity": self.identity.to_mapping(),
            "chunk_ids": list(self.chunk_ids),
            "persisted": self.persisted,
            "maturity": self.maturity.to_mapping(),
            "state": self.state,
            "retry_of": self.retry_of,
            "digest": self.digest,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> SubBatchRecord:
        identity_raw = raw.get("identity")
        if not isinstance(identity_raw, Mapping):
            raise ValueError("missing identity")
        chunk_ids_raw = raw.get("chunk_ids")
        if not isinstance(chunk_ids_raw, list) or not all(
            isinstance(item, str) for item in chunk_ids_raw
        ):
            raise ValueError("invalid chunk_ids")
        retry_raw = raw.get("retry_of")
        if retry_raw is not None and (
            isinstance(retry_raw, bool) or not isinstance(retry_raw, int)
        ):
            raise ValueError("invalid retry_of")
        digest = raw.get("digest")
        if not isinstance(digest, str):
            raise ValueError("invalid digest")
        return cls(
            identity=SubBatchIdentity.from_mapping(identity_raw),
            chunk_ids=tuple(chunk_ids_raw),
            persisted=_as_int(raw, "persisted"),
            maturity=VisualMaturityLedger.from_mapping(
                _as_int_mapping(raw.get("maturity"), "maturity")
            ),
            state=_as_str(raw, "state"),
            retry_of=retry_raw,
            digest=digest,
        )


def compute_record_digest(record: SubBatchRecord) -> str:
    """Content digest of every record field except the digest itself."""
    payload: dict[str, object] = {
        "identity": record.identity.to_mapping(),
        "chunk_ids": list(record.chunk_ids),
        "persisted": record.persisted,
        "maturity": record.maturity.to_mapping(),
        "state": record.state,
        "retry_of": record.retry_of,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# --- Manifest ----------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ManifestHeader:
    """Immutable identity of one ingestion run."""

    tenant_id: str
    run_id: str
    source_digest: str
    policy_version: str
    transform_version: str
    generation: int = 0

    def __post_init__(self) -> None:
        validate_identifier(self.tenant_id, field="tenant_id")
        validate_identifier(self.run_id, field="run_id")
        if len(self.source_digest) != 64:
            raise ValueError("source digest must be sha256 hex")
        if self.generation < 0:
            raise ValueError("generation must be >= 0")

    def to_mapping(self) -> dict[str, object]:
        return {
            "tenant_id": self.tenant_id,
            "run_id": self.run_id,
            "source_digest": self.source_digest,
            "policy_version": self.policy_version,
            "transform_version": self.transform_version,
            "generation": self.generation,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> ManifestHeader:
        return cls(
            tenant_id=_as_str(raw, "tenant_id"),
            run_id=_as_str(raw, "run_id"),
            source_digest=_as_str(raw, "source_digest"),
            policy_version=_as_str(raw, "policy_version"),
            transform_version=_as_str(raw, "transform_version"),
            generation=_as_int(raw, "generation"),
        )


@dataclass(frozen=True, slots=True)
class WindowManifest:
    """Aggregate of the active attempt of one window."""

    window_index: int
    attempt: int
    state: str
    records: tuple[SubBatchRecord, ...]

    @property
    def requested(self) -> int:
        return sum(record.requested for record in self.records)

    @property
    def persisted(self) -> int:
        return sum(record.persisted for record in self.records)

    @property
    def quarantined(self) -> int:
        return sum(record.quarantined for record in self.records)

    @property
    def failed(self) -> int:
        return sum(record.failed for record in self.records)

    @property
    def maturity(self) -> VisualMaturityLedger:
        ledger = VisualMaturityLedger()
        for record in self.records:
            ledger = ledger.plus(record.maturity)
        return ledger

    @property
    def is_square(self) -> bool:
        if not self.maturity.is_square(self.requested):
            return False
        if self.persisted != (
            self.maturity.enriched
            + self.maturity.reused
            + self.maturity.plain
            + self.maturity.deferred
        ):
            return False
        if self.quarantined != self.maturity.degraded:
            return False
        return self.requested == self.persisted + self.quarantined + self.failed


@dataclass(frozen=True, slots=True)
class IngestionRunManifest:
    """Run header plus append-only sub-batch records and terminal state."""

    header: ManifestHeader
    records: tuple[SubBatchRecord, ...] = ()
    terminal_state: str | None = None
    corrupt_records: int = 0

    def __post_init__(self) -> None:
        if self.terminal_state is not None and self.terminal_state not in RUN_TERMINAL_STATES:
            raise ValueError("unknown terminal state")
        if self.corrupt_records < 0:
            raise ValueError("corrupt_records must be >= 0")

    @property
    def tenant_id(self) -> str:
        return self.header.tenant_id

    @property
    def run_id(self) -> str:
        return self.header.run_id

    def with_record(self, record: SubBatchRecord) -> IngestionRunManifest:
        if (
            record.identity.tenant_id != self.header.tenant_id
            or record.identity.run_id != self.header.run_id
        ):
            raise ValueError("record identity does not match manifest")
        return replace(self, records=(*self.records, record))

    def with_terminal(self, state: str) -> IngestionRunManifest:
        if state not in RUN_TERMINAL_STATES:
            raise ValueError("unknown terminal state")
        return replace(self, terminal_state=state)

    def with_corrupt_records(self, count: int) -> IngestionRunManifest:
        return replace(self, corrupt_records=self.corrupt_records + max(0, count))

    def latest_records(self) -> tuple[SubBatchRecord, ...]:
        """Last event per identity, in hierarchical order."""
        latest: dict[SubBatchIdentity, SubBatchRecord] = {}
        for record in self.records:
            latest[record.identity] = record
        return tuple(latest[key] for key in sorted(latest, key=_identity_sort_key))

    def windows(self) -> tuple[WindowManifest, ...]:
        latest = self.latest_records()
        grouped: dict[int, list[SubBatchRecord]] = {}
        for record in latest:
            grouped.setdefault(record.identity.window_index, []).append(record)
        windows: list[WindowManifest] = []
        for window_index in sorted(grouped):
            all_records = grouped[window_index]
            attempt = max(record.identity.attempt for record in all_records)
            attempt_records = tuple(
                record for record in all_records if record.identity.attempt == attempt
            )
            retry_ceiling = max(
                (record.retry_of for record in attempt_records if record.retry_of is not None),
                default=-1,
            )
            active = tuple(
                record
                for record in attempt_records
                if not (
                    record.state == COMMIT_FAILED
                    and record.identity.sub_batch_index <= retry_ceiling
                )
            )
            if any(record.state == COMMIT_QUARANTINED for record in active):
                state = WINDOW_QUARANTINED
            elif any(record.state == COMMIT_FAILED for record in active):
                state = WINDOW_PARTIAL
            elif active and all(record.state == COMMIT_COMMITTED for record in active):
                state = WINDOW_COMMITTED
            else:
                state = WINDOW_OPEN
            windows.append(WindowManifest(window_index, attempt, state, active))
        return tuple(windows)


# --- Resume planning ---------------------------------------------------
@dataclass(frozen=True, slots=True)
class WindowResume:
    """Resumption decision for one window."""

    window_index: int
    attempt: int
    next_sub_batch_index: int
    retry_targets: tuple[int, ...]
    committed_chunk_ids: tuple[str, ...]
    quarantined: bool = False


@dataclass(frozen=True, slots=True)
class ResumePlan:
    """Read-only resumption view consumed by enrichment and persistence."""

    windows: tuple[WindowResume, ...] = ()

    @property
    def committed_chunk_ids(self) -> frozenset[str]:
        return frozenset(
            chunk_id for window in self.windows for chunk_id in window.committed_chunk_ids
        )

    @property
    def quarantined_windows(self) -> frozenset[int]:
        return frozenset(window.window_index for window in self.windows if window.quarantined)

    def for_window(self, window_index: int) -> WindowResume | None:
        for window in self.windows:
            if window.window_index == window_index:
                return window
        return None


def plan_resume(manifest: IngestionRunManifest) -> ResumePlan:
    """Plan deterministic resumption from trusted committed sub-batches."""
    planned: list[WindowResume] = []
    for window in manifest.windows():
        next_index = (
            max((record.identity.sub_batch_index for record in window.records), default=-1) + 1
        )
        if window.state == WINDOW_QUARANTINED:
            planned.append(
                WindowResume(
                    window_index=window.window_index,
                    attempt=window.attempt + 1,
                    next_sub_batch_index=0,
                    retry_targets=(),
                    committed_chunk_ids=(),
                    quarantined=True,
                )
            )
            continue
        retry_targets = tuple(
            sorted(
                record.identity.sub_batch_index
                for record in window.records
                if record.state == COMMIT_FAILED
            )
        )
        committed = tuple(
            sorted(
                {
                    chunk_id
                    for record in window.records
                    if record.trusted
                    for chunk_id in record.chunk_ids
                }
            )
        )
        planned.append(
            WindowResume(
                window_index=window.window_index,
                attempt=window.attempt,
                next_sub_batch_index=next_index,
                retry_targets=retry_targets,
                committed_chunk_ids=committed,
            )
        )
    return ResumePlan(tuple(planned))


# --- Integrity ---------------------------------------------------------
@dataclass(frozen=True, slots=True)
class IntegrityReport:
    """Closed outcome of manifest verification."""

    state: str = INTEGRITY_OK
    reasons: tuple[str, ...] = ()
    windows: int = 0
    trusted_sub_batches: int = 0

    @property
    def is_valid(self) -> bool:
        return self.state == INTEGRITY_OK


def verify_manifest(manifest: IngestionRunManifest) -> IntegrityReport:
    """Verify identity, digests, per-window accounting and unit uniqueness."""
    reasons: set[str] = set()
    if manifest.corrupt_records > 0:
        reasons.add(INTEGRITY_CORRUPT_RECORD)

    header = manifest.header
    seen_identities: dict[SubBatchIdentity, str] = {}
    for record in manifest.records:
        identity = record.identity
        if identity.tenant_id != header.tenant_id:
            reasons.add(INTEGRITY_TENANT_MISMATCH)
        elif identity.run_id != header.run_id:
            reasons.add(INTEGRITY_IDENTITY_MISMATCH)
        previous_digest = seen_identities.get(identity)
        if previous_digest is not None and previous_digest != record.digest:
            reasons.add(INTEGRITY_CORRUPT_RECORD)
        seen_identities[identity] = record.digest
        if record.digest != compute_record_digest(record):
            reasons.add(INTEGRITY_DIGEST_MISMATCH)

    windows = manifest.windows()
    # retry_of references a superseded record that stays in the historical
    # manifest even when excluded from the active window records.
    history_indices: dict[int, set[int]] = {}
    for record in manifest.latest_records():
        history_indices.setdefault(record.identity.window_index, set()).add(
            record.identity.sub_batch_index
        )
    trusted = 0
    for window in windows:
        indices = history_indices.get(window.window_index, set())
        for record in window.records:
            if record.retry_of is not None and record.retry_of not in indices:
                reasons.add(INTEGRITY_IDENTITY_MISMATCH)
            if record.state == COMMIT_COMMITTED and (not record.is_square or record.pending):
                reasons.add(INTEGRITY_ACCOUNTING_MISMATCH)
            if record.trusted:
                trusted += 1
        if window.state != WINDOW_QUARANTINED and not window.is_square:
            reasons.add(INTEGRITY_ACCOUNTING_MISMATCH)
        units = [
            chunk_id
            for record in window.records
            if record.state == COMMIT_COMMITTED
            for chunk_id in record.chunk_ids
        ]
        if len(units) != len(set(units)):
            reasons.add(INTEGRITY_DUPLICATE_UNIT)
        expected = set(range(max(indices) + 1)) if indices else set()
        if indices != expected:
            reasons.add(INTEGRITY_CORRUPT_RECORD)

    ordered = tuple(reason for reason in INTEGRITY_REASON_ORDER if reason in reasons)
    state = INTEGRITY_OK if not ordered else ordered[0]
    return IntegrityReport(
        state=state, reasons=ordered, windows=len(windows), trusted_sub_batches=trusted
    )
