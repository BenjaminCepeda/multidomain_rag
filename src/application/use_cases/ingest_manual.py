# Spec anchor: [[spec-multimodal-flows]] §8.5/§8.6/§8.9/§8.10/§8.11 · [[spec-technical-debt]]
# Spec anchor: [[spec-phase4-a-ingest-integrity]] · [[spec-phase4-c-visual-role-lifecycle]]
# Contract: [[spec-contracts-schemas]] §10.7/§10.10/§10.11/§10.12
# src/application/use_cases/ingest_manual.py
import logging
import os
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from threading import Lock

from src.application.dtos.ingestion_dtos import IngestionRequestDTO, IngestionResultDTO
from src.domain.exceptions.core_errors import LLMInferenceError, PersistenceIntegrityError
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.telemetry import LLMCallMetrics
from src.domain.models.visual_coverage import (
    VISUAL_STATE_CONSOLIDATED,
    VISUAL_STATE_NOT_APPLICABLE,
    VISUAL_STATE_PENDING,
)
from src.domain.ports.document_extractor import IDocumentExtractor
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.ingestion_manifest import (
    ICheckpointRegistry,
    IManifestIntegrityVerifier,
    IManifestLifecycle,
)
from src.domain.ports.llm_engine import ILLMEngine
from src.domain.ports.source_purge_invalidation import IRuntimeStateInvalidator
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.visual_enrichment_cache import (
    IVisualEnrichmentCache,
    VisualEnrichmentCacheKey,
)
from src.domain.services import visual_enrichment_policy as enrichment_policy
from src.domain.services.file_fingerprint import compute_file_sha256
from src.domain.services.hierarchical_persistence import (
    COMMIT_COMMITTED,
    COMMIT_FAILED,
    COMMIT_QUARANTINED,
    INTEGRITY_OK,
    MATURITY_DEFERRED,
    MATURITY_DEGRADED,
    MATURITY_ENRICHED,
    MATURITY_PLAIN,
    MATURITY_REUSED,
    RUN_COMPLETED,
    RUN_QUARANTINED,
    WINDOW_COMMITTED,
    WINDOW_PARTIAL,
    WINDOW_QUARANTINED,
    IngestionRunManifest,
    ManifestHeader,
    ResumePlan,
    SubBatchIdentity,
    SubBatchRecord,
    VisualMaturityLedger,
    WindowResume,
    build_run_id,
    compute_source_digest,
    plan_resume,
    validate_identifier,
    verify_manifest,
)
from src.domain.services.ingest_completion import (
    ACCOUNTING_SQUARE,
    RETENTION_CLEANED,
    RETENTION_CLEANUP_FAILED,
    VISUAL_COVERAGE_COMPLETE,
    CatalogProjection,
    CompletionEvidence,
    decide_base_visual_commit,
    decide_catalog_projection,
    decide_completion,
    decide_retention,
    decide_visual_coverage,
    decide_visual_lane_deescalation,
    evidence_from_manifest,
)
from src.domain.services.visual_coverage import with_visual_state
from src.domain.services.visual_enrichment import (
    apply_visual_enrichment,
    enrich_visual_representation,
)
from src.domain.services.visual_enrichment_cache import InMemoryVisualEnrichmentCache
from src.domain.services.visual_enrichment_guard import SAFE_ABORT_MESSAGE, VisualEnrichmentGuard
from src.domain.services.visual_enrichment_identity import (
    ADMISSION_DUPLICATE,
    ADMISSION_POLICY_OVERRIDE,
    VisualEnrichmentAdmission,
    VisualEnrichmentCheckpoint,
    plan_artifact_cleanup,
)
from src.domain.services.visual_enrichment_pacer import (
    COOLDOWN_BUDGET_EXHAUSTED,
    VisualEnrichmentPacer,
)
from src.domain.services.visual_enrichment_policy import (
    VisualSkipReason,
    plan_visual_enrichment,
)
from src.domain.services.visual_enrichment_telemetry import VisualEnrichmentTelemetry
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

MICRO_BATCH_SIZE = 250


@dataclass(frozen=True, slots=True)
class FileProcessingOutcome:
    """Per-file result with closed maturity and stage timings."""

    path: str
    chunks: list[ManualChunk]
    chunk_count: int
    images_count: int
    degraded_count: int
    deferred_count: int
    resumed_units: int
    extraction_seconds: float
    enrichment_seconds: float
    maturity: dict[str, str]


@dataclass(slots=True)
class CommitOutcome:
    """Aggregated durable-commit result for one window."""

    indexed: int = 0
    embed_seconds: float = 0.0
    upsert_seconds: float = 0.0
    checkpoint_seconds: float = 0.0
    sub_batches_committed: int = 0
    sub_batches_failed: int = 0
    sub_batches_quarantined: int = 0


class IngestManualUseCase(IRuntimeStateInvalidator):
    """Use case responsible for processing and indexing technical manuals."""

    def __init__(
        self,
        extractor: IDocumentExtractor,
        repository: IVectorRepository,
        embedding: IEmbeddingService,
        settings: Settings | None = None,
        llm_engine: ILLMEngine | None = None,
        visual_enrichment_cache: IVisualEnrichmentCache | None = None,
        visual_enrichment_guard: VisualEnrichmentGuard | None = None,
        visual_enrichment_pacer: VisualEnrichmentPacer | None = None,
        visual_enrichment_admission: VisualEnrichmentAdmission | None = None,
        manifest_store: IManifestLifecycle | None = None,
        checkpoint_registry: ICheckpointRegistry | None = None,
        integrity_verifier: IManifestIntegrityVerifier | None = None,
    ) -> None:
        self._extractor: IDocumentExtractor = extractor
        self._repository: IVectorRepository = repository
        self._embedding: IEmbeddingService = embedding
        self._settings = settings or Settings()
        self._max_workers = int(getattr(self._settings, "ingest_max_workers", 4))
        self._sub_batch_size = max(
            1, int(getattr(self._settings, "ingestion_sub_batch_size", MICRO_BATCH_SIZE))
        )
        self._llm_engine = llm_engine
        self._visual_guard = visual_enrichment_guard
        self._visual_pacer = visual_enrichment_pacer
        self._visual_admission = visual_enrichment_admission
        self._manifest_store = manifest_store
        self._checkpoint_registry = checkpoint_registry
        self._integrity_verifier = integrity_verifier
        self._reference_inference_ms: dict[str, float] = {}
        self._visual_cache: IVisualEnrichmentCache | None = (
            visual_enrichment_cache
            if visual_enrichment_cache is not None
            else InMemoryVisualEnrichmentCache()
            if self._settings.visual_enrichment_cache_enabled
            else None
        )

    def invalidate_runtime_state(self, tenant_id: str) -> None:
        """Discard cached visual representations and latency baselines after purge."""
        validate_identifier(tenant_id, field="tenant_id")
        if self._visual_cache is not None:
            invalidate = getattr(self._visual_cache, "invalidate", None)
            if callable(invalidate):
                invalidate(tenant_id)
        self._reference_inference_ms.clear()
        logger.info(
            "PURGE_INVALIDATION | action=invalidate_runtime_state "
            "| component=ingest_manual | status=ok | tenant_id=%s",
            tenant_id,
        )

    def _worker_plan(self) -> tuple[int, int, str]:
        """Return ``(configured, effective, source)`` for ingestion workers.

        The VLM is serialized (semaphore=1 + heavy-model mutual exclusion) on
        the 32 GB WSL station, so a single file worker remains the guardrail
        whenever visual enrichment is active. The source is explicit so the
        log never attributes the containment cap to ``INGEST_MAX_WORKERS``.
        """
        configured = max(1, self._max_workers)
        deferred = bool(getattr(self._settings, "ingest_deferred_visual_enrichment_enabled", False))
        if (
            self._llm_engine is not None
            and self._settings.ingest_vlm_enrichment_enabled
            and not deferred
        ):
            return configured, 1, "vlm_serial_guard"
        return configured, configured, "settings.ingest_max_workers"

    def _effective_max_workers(self) -> int:
        """Contain VLM contention: one file worker when serialized VLM is active."""
        return self._worker_plan()[1]

    def _consume_llm_call_metrics(self) -> LLMCallMetrics | None:
        """Drain this thread's last adapter metrics when the engine supports them."""
        if self._llm_engine is None:
            return None
        consume = getattr(self._llm_engine, "consume_call_metrics", None)
        if not callable(consume):
            return None
        try:
            metrics: LLMCallMetrics | None = consume()
        except Exception:
            return None
        return metrics

    def _build_pacer(self) -> VisualEnrichmentPacer:
        """Create the tenant-partitioned adaptive cooldown service from settings."""
        return VisualEnrichmentPacer(
            enabled=bool(getattr(self._settings, "ingest_adaptive_cooldown_enabled", True)),
            window_size=int(getattr(self._settings, "ingest_adaptive_cooldown_window", 5)),
            ratio=float(getattr(self._settings, "ingest_adaptive_cooldown_ratio", 1.10)),
            min_increase_ms=float(
                getattr(self._settings, "ingest_adaptive_cooldown_min_increase_ms", 3000.0)
            ),
            base_cooldown_ms=float(
                getattr(self._settings, "ingest_adaptive_cooldown_base_ms", 8000.0)
            ),
            max_cooldown_ms=float(
                getattr(self._settings, "ingest_adaptive_cooldown_max_ms", 20000.0)
            ),
            budget_ms=float(getattr(self._settings, "ingest_adaptive_cooldown_budget_ms", 60000.0)),
        )

    def _cleanup_artifacts(
        self,
        tenant_id: str,
        chunks: list[ManualChunk],
        telemetry: VisualEnrichmentTelemetry,
        *,
        protected: list[ManualChunk] | None = None,
    ) -> bool:
        """Remove only orphan derived artifacts under extracted_images_dir (zero-leak).

        Returns ``False`` when any deletion failed so the caller can downgrade
        the retention outcome without invalidating the durable commit.
        """
        if not bool(getattr(self._settings, "ingest_artifact_cleanup_enabled", True)):
            return True
        failed = False
        for path in plan_artifact_cleanup(
            chunks, self._settings.extracted_images_dir, exclude=protected or ()
        ):
            try:
                os.unlink(path)
                telemetry.record_artifacts_cleaned(tenant_id, 1)
            except OSError:
                failed = True
                telemetry.record_artifact_cleanup_failure(tenant_id)
        return not failed

    def _retain_artifacts(
        self,
        tenant_id: str,
        chunks: list[ManualChunk],
        telemetry: VisualEnrichmentTelemetry,
        *,
        protected: list[ManualChunk] | None = None,
        reason_code: str,
    ) -> None:
        """Account for retained derived artifacts without exposing paths (SAD-16)."""
        planned = plan_artifact_cleanup(
            chunks, self._settings.extracted_images_dir, exclude=protected or ()
        )
        if planned:
            telemetry.record_artifacts_retained(tenant_id, len(planned), reason_code)

    def _protected_chunks(
        self,
        manifest: IngestionRunManifest | None,
        confirmed: list[ManualChunk],
        all_chunks: list[ManualChunk],
    ) -> list[ManualChunk]:
        """Protect confirmed chunks resolved from durable manifest plus in-memory set."""
        protected = list(confirmed)
        if manifest is None:
            return protected
        committed_ids = {
            chunk_id
            for record in manifest.latest_records()
            if record.state == COMMIT_COMMITTED
            for chunk_id in record.chunk_ids
        }
        protected.extend(chunk for chunk in all_chunks if str(chunk.chunk_id) in committed_ids)
        return protected

    def _completion_evidence(
        self,
        manifest: IngestionRunManifest | None,
        *,
        tenant_id: str,
        run_closed: bool,
        persisted_units: int,
        sub_batches_failed: int,
        sub_batches_quarantined: int,
        windows_quarantined: int,
        integrity_state: str,
        aborted: bool = False,
    ) -> CompletionEvidence:
        evidence = evidence_from_manifest(
            manifest,
            run_closed=run_closed,
            persisted_units=persisted_units,
            sub_batches_failed=sub_batches_failed,
            sub_batches_quarantined=sub_batches_quarantined,
            integrity_state=integrity_state,
            aborted=aborted,
            tenant_id=tenant_id,
        )
        if windows_quarantined > 0:
            evidence = replace(
                evidence,
                windows_quarantined=evidence.windows_quarantined + windows_quarantined,
            )
        return evidence

    def _verify_integrity(self, manifest: IngestionRunManifest | None) -> str:
        if manifest is None:
            return INTEGRITY_OK
        report = (
            self._integrity_verifier.verify(manifest)
            if self._integrity_verifier is not None
            else verify_manifest(manifest)
        )
        return report.state

    def _commit_window(
        self,
        window_chunks: list[ManualChunk],
        maturity: Mapping[str, str],
        telemetry: VisualEnrichmentTelemetry,
        tenant_id: str,
        run_id: str,
        window_index: int,
        window_count: int,
        *,
        resume: WindowResume | None = None,
        manifest: IngestionRunManifest | None = None,
    ) -> tuple[CommitOutcome, IngestionRunManifest | None]:
        """Persist one window as durable sub-batches and report closed transitions.

        Each sub-batch is the atomic resumption boundary: embed, idempotent upsert
        by chunk id, then a durable manifest record. A failed sub-batch stays in
        the manifest and is retried later (``retry_of`` supersedes it), so one
        failure neither aborts the document nor loses already committed units.
        A degraded or non-square sub-batch is quarantined and never trusted.
        ``windows_committed`` counts only fully committed windows; checkpoints
        count committed sub-batches.

        Returns the aggregated outcome and the updated in-memory manifest.
        """
        outcome = CommitOutcome()
        if not window_chunks:
            return outcome, manifest
        commit_started = time.perf_counter()
        attempt = resume.attempt if resume is not None else 0
        next_index = resume.next_sub_batch_index if resume is not None else 0
        retry_ceiling = (
            max(resume.retry_targets) if resume is not None and resume.retry_targets else None
        )
        for offset, start in enumerate(range(0, len(window_chunks), self._sub_batch_size)):
            batch = window_chunks[start : start + self._sub_batch_size]
            sub_index = next_index + offset
            retry_of = retry_ceiling if offset == 0 else None
            persisted = 0
            state = COMMIT_COMMITTED
            error: Exception | None = None
            vectors: list[EmbeddingVector] = []
            embed_started = time.perf_counter()
            try:
                vectors = self._embedding.embed_chunks(batch)
            except Exception as exc:
                error = exc
            outcome.embed_seconds += time.perf_counter() - embed_started
            if error is None:
                upsert_started = time.perf_counter()
                try:
                    self._repository.upsert(batch, vectors)
                    persisted = len(batch)
                except Exception as exc:
                    error = exc
                finally:
                    outcome.upsert_seconds += time.perf_counter() - upsert_started
            if error is not None:
                state = COMMIT_FAILED
                logger.error("INGEST_UPSERT | action=failed | error_type=%s", type(error).__name__)

            counts: Counter[str] = Counter(
                maturity.get(str(chunk.chunk_id), MATURITY_PLAIN) for chunk in batch
            )
            ledger = VisualMaturityLedger.from_mapping(dict(counts))
            if state == COMMIT_FAILED:
                # Nothing was made durable: non-degraded units are pending for
                # the next attempt even if enrichment already succeeded.
                ledger = VisualMaturityLedger(
                    degraded=ledger.degraded,
                    pending=max(0, len(batch) - ledger.degraded),
                )
            chunk_ids = tuple(str(chunk.chunk_id) for chunk in batch)
            identity = SubBatchIdentity(
                tenant_id=tenant_id,
                run_id=run_id,
                window_index=window_index,
                attempt=attempt,
                sub_batch_index=sub_index,
            )
            record = SubBatchRecord.create(
                identity=identity,
                chunk_ids=chunk_ids,
                persisted=persisted,
                maturity=ledger,
                state=state,
                retry_of=retry_of,
            )
            if record.state == COMMIT_COMMITTED and (not record.is_square or record.pending):
                record = SubBatchRecord.create(
                    identity=identity,
                    chunk_ids=chunk_ids,
                    persisted=persisted,
                    maturity=ledger,
                    state=COMMIT_QUARANTINED,
                    retry_of=retry_of,
                )
            durable = True
            if manifest is not None:
                try:
                    if record.state == COMMIT_COMMITTED and self._checkpoint_registry is not None:
                        self._checkpoint_registry.register(record)
                    elif self._manifest_store is not None:
                        self._manifest_store.append_record(record)
                    manifest = manifest.with_record(record)
                except Exception as exc:
                    durable = False
                    logger.error(
                        "INGEST_MANIFEST | action=append_failed | error_type=%s",
                        type(exc).__name__,
                    )
            if record.state == COMMIT_COMMITTED and durable:
                outcome.sub_batches_committed += 1
                outcome.indexed += record.persisted
                telemetry.record_sub_batch_committed(tenant_id)
                telemetry.record_checkpoint(tenant_id)
            elif record.state == COMMIT_QUARANTINED:
                outcome.sub_batches_quarantined += 1
                telemetry.record_sub_batch_quarantined(tenant_id)
            else:
                outcome.sub_batches_failed += 1
                telemetry.record_sub_batch_failed(tenant_id)

        if outcome.sub_batches_quarantined:
            telemetry.record_window_quarantined(tenant_id)
            window_state = WINDOW_QUARANTINED
        elif outcome.sub_batches_failed:
            telemetry.record_window_partial(tenant_id)
            window_state = WINDOW_PARTIAL
        else:
            telemetry.record_window_committed(tenant_id)
            window_state = WINDOW_COMMITTED
            checkpoint = VisualEnrichmentCheckpoint(
                tenant_id=tenant_id,
                run_id=run_id,
                window_index=window_index,
                window_count=window_count,
                chunks_persisted=outcome.indexed,
            )
            logger.info(
                "VISUAL_ENRICHMENT_CHECKPOINT | run_id=%s | window_index=%d | window_count=%d "
                "| chunks=%d | requested=%d | degraded_persisted=%d | accounting=%s",
                checkpoint.run_id,
                checkpoint.window_index,
                checkpoint.window_count,
                checkpoint.chunks_persisted,
                len(window_chunks),
                checkpoint.degraded_persisted,
                checkpoint.accounting,
            )
        outcome.checkpoint_seconds = time.perf_counter() - commit_started
        logger.info(
            "VISUAL_ENRICHMENT_WINDOW | state=%s | window_index=%d | window_count=%d "
            "| requested=%d | persisted=%d | failed=%d | quarantined=%d | sub_batches=%d "
            "| checkpoint_ms=%.1f",
            window_state,
            window_index,
            window_count,
            len(window_chunks),
            outcome.indexed,
            outcome.sub_batches_failed,
            outcome.sub_batches_quarantined,
            outcome.sub_batches_committed
            + outcome.sub_batches_failed
            + outcome.sub_batches_quarantined,
            outcome.checkpoint_seconds * 1000.0,
        )
        telemetry.record_checkpoint_consolidation(tenant_id, outcome.checkpoint_seconds * 1000.0)
        return outcome, manifest

    def _enrich_visual_chunks(
        self,
        chunks: list[ManualChunk],
        *,
        guard: VisualEnrichmentGuard,
        telemetry: VisualEnrichmentTelemetry,
        pacer: VisualEnrichmentPacer | None,
        admission: VisualEnrichmentAdmission,
        window_representations: dict[VisualEnrichmentCacheKey, dict[str, object]],
    ) -> tuple[list[ManualChunk], int, int, dict[str, str]]:
        """Enrich eligible visual chunks with identity admission, reuse and containment.

        Canonical duplicates collapse before any VLM call. Cache reuse and collapsed
        duplicates are neutral for both the availability streak and the latency
        moving average. Degraded outcomes never enter the cache or window reuse map.
        Returns the enriched chunks, the degraded count and the closed visual
        maturity of every returned unit (``plain|enriched|reused|degraded``).
        """
        maturity: dict[str, str] = {str(chunk.chunk_id): MATURITY_PLAIN for chunk in chunks}
        if bool(getattr(self._settings, "ingest_deferred_visual_enrichment_enabled", False)):
            # P3.B base lane: never block on the VLM. Persist visual metadata and
            # an explicit pending state; the reentrant lane consolidates later.
            deferred_chunks: list[ManualChunk] = []
            for chunk in chunks:
                plan = plan_visual_enrichment(chunk)
                chunk_id = str(chunk.chunk_id)
                if not chunk.is_visual:
                    deferred_chunks.append(chunk)
                elif plan.skip_reason == VisualSkipReason.ALREADY_CURRENT:
                    deferred_chunks.append(with_visual_state(chunk, VISUAL_STATE_CONSOLIDATED))
                    maturity[chunk_id] = MATURITY_REUSED
                elif plan.eligible and plan.asset is not None and os.path.isfile(plan.asset.path):
                    deferred_chunks.append(with_visual_state(chunk, VISUAL_STATE_PENDING))
                    maturity[chunk_id] = MATURITY_DEFERRED
                else:
                    deferred_chunks.append(with_visual_state(chunk, VISUAL_STATE_NOT_APPLICABLE))
            return deferred_chunks, 0, 0, maturity
        if self._llm_engine is None or not self._settings.ingest_vlm_enrichment_enabled:
            return chunks, 0, 0, maturity

        enriched: list[ManualChunk] = []
        tenant_id = str(getattr(self._settings, "tenant_id", "default"))
        force_reingest = bool(getattr(self._settings, "ingest_vlm_force_reingest", False))
        degraded_count = 0
        deferred_count = 0
        defer_visual_lane = False
        defer_reason = "none"

        for chunk in chunks:
            plan = plan_visual_enrichment(chunk)
            call_started = time.perf_counter()

            if not plan.eligible or plan.asset is None or plan.visual_kind is None:
                reason = plan.skip_reason or VisualSkipReason.UNEXPECTED_ERROR
                telemetry.record_chunk(
                    tenant_id,
                    pre_degraded=plan.pre_degraded,
                    no_context=not plan.has_context,
                    skip_reason=reason.value,
                )
                enriched.append(chunk)
                continue

            telemetry.record_chunk(
                tenant_id,
                eligible=True,
                pre_degraded=plan.pre_degraded,
                no_context=not plan.has_context,
            )

            asset_path = plan.asset.path
            if not os.path.isfile(asset_path):
                telemetry.record_eligible_skip(tenant_id, VisualSkipReason.ASSET_MISSING.value)
                enriched.append(chunk)
                continue

            if defer_visual_lane:
                # Base lane stays available: commit this visual unit as pending
                # for the reentrant P3.B lane, with zero further VLM calls.
                maturity[str(chunk.chunk_id)] = MATURITY_DEFERRED
                deferred_count += 1
                telemetry.record_eligible_skip(tenant_id, defer_reason)
                telemetry.record_visual_deferred(tenant_id, 1)
                enriched.append(with_visual_state(chunk, VISUAL_STATE_PENDING))
                continue

            guard.check_before_inference(tenant_id)

            cache_key: VisualEnrichmentCacheKey | None = None
            try:
                cache_key = VisualEnrichmentCacheKey(
                    tenant_id=tenant_id,
                    asset_sha256=compute_file_sha256(asset_path),
                    policy_version=enrichment_policy.VLM_ENRICHMENT_POLICY_VERSION,
                    transform_version=enrichment_policy.VISUAL_TRANSFORM_VERSION,
                    visual_kind=plan.visual_kind.value,
                )
            except Exception:
                telemetry.record_cache_lookup_failure(tenant_id)
                logger.warning(
                    "VISUAL_ENRICHMENT_CACHE | action=lookup_failed | reason=cache_error"
                )
                enriched.append(chunk)
                continue

            decision = admission.admit(tenant_id, cache_key, force_reingest=force_reingest)
            if decision.action == ADMISSION_DUPLICATE:
                telemetry.record_dedup_collapsed(tenant_id)
                representation = window_representations.get(cache_key)
                if representation is not None:
                    elapsed_ms = (time.perf_counter() - call_started) * 1000
                    telemetry.record_reuse(tenant_id, elapsed_ms)
                    maturity[str(chunk.chunk_id)] = MATURITY_REUSED
                    logger.info(
                        "VISUAL_ENRICHMENT | kind=%s | source=cache | action=enriched | "
                        "reason=duplicate | elapsed_ms=%.1f",
                        plan.visual_kind.value,
                        elapsed_ms,
                    )
                    enriched.append(apply_visual_enrichment(chunk, representation))
                    continue
            elif decision.action == ADMISSION_POLICY_OVERRIDE:
                telemetry.record_policy_override(tenant_id)

            cached: dict[str, object] | None = None
            if self._visual_cache is not None and not force_reingest:
                try:
                    cached = self._visual_cache.get(cache_key)
                except Exception:
                    telemetry.record_cache_lookup_failure(tenant_id)
                    logger.warning(
                        "VISUAL_ENRICHMENT_CACHE | action=lookup_failed | reason=cache_error"
                    )
                else:
                    if cached is None:
                        telemetry.record_cache_miss(tenant_id)
            else:
                telemetry.record_cache_miss(tenant_id)

            try:
                if cached is not None:
                    representation = cached
                    window_representations[cache_key] = representation
                    result_chunk = apply_visual_enrichment(chunk, representation)
                    telemetry.record_reuse(tenant_id, (time.perf_counter() - call_started) * 1000)
                    maturity[str(chunk.chunk_id)] = MATURITY_REUSED
                    logger.info(
                        "VISUAL_ENRICHMENT | kind=%s | source=cache | action=enriched | "
                        "reason=none | elapsed_ms=%.1f",
                        plan.visual_kind.value,
                        (time.perf_counter() - call_started) * 1000,
                    )
                    enriched.append(result_chunk)
                    continue

                if pacer is not None:
                    cooldown_reason, cooldown_ms = pacer.acquire(tenant_id)
                    if cooldown_reason == COOLDOWN_BUDGET_EXHAUSTED:
                        telemetry.record_cooldown_budget_exhausted(tenant_id)
                        defer_visual_lane, defer_reason = decide_visual_lane_deescalation(
                            cooldown_budget_exhausted=True
                        )
                    elif cooldown_reason is not None and cooldown_ms > 0:
                        telemetry.record_cooldown(tenant_id, cooldown_reason, cooldown_ms)
                        logger.info(
                            "VISUAL_ENRICHMENT | action=cooldown | reason=%s | duration_ms=%.1f",
                            cooldown_reason,
                            cooldown_ms,
                        )
                representation = enrich_visual_representation(
                    llm_engine=self._llm_engine,
                    image_path=asset_path,
                    visual_kind=plan.visual_kind,
                    image_title=str(chunk.metadata.get("image_title", "")),
                    context_window=str(chunk.metadata.get("surrounding_text_context", "")),
                )
                latency_ms = (time.perf_counter() - call_started) * 1000
                call_metrics = self._consume_llm_call_metrics()
                queue_ms = 0.0
                role_ms = 0.0
                transport_ms = 0.0
                if call_metrics is not None:
                    queue_ms = max(0.0, call_metrics.queue_wait_seconds * 1000.0)
                    role_ms = max(0.0, call_metrics.role_activation_seconds * 1000.0)
                    transport_ms = max(0.0, call_metrics.transport_seconds * 1000.0)
                    telemetry.record_vlm_breakdown(
                        tenant_id,
                        queue_ms=queue_ms,
                        role_activation_ms=role_ms,
                        transport_ms=transport_ms,
                    )
                vlm_ms = (
                    call_metrics.total_seconds * 1000.0 if call_metrics is not None else latency_ms
                )
                residual_ms = max(0.0, vlm_ms - queue_ms - role_ms - transport_ms)
                degraded = bool(representation.get("degraded", False))
                reason_code = (
                    str(representation.get("degradation_reason") or "vlm_error")
                    if degraded
                    else "none"
                )
                telemetry.record_dispatch_unique(tenant_id)
                tripped = guard.record_outcome(tenant_id, degraded, reason_code)
                telemetry.record_inference(
                    tenant_id,
                    latency_ms,
                    degraded=degraded,
                    reason_code=reason_code,
                )
                if degraded:
                    degraded_count += 1
                    maturity[str(chunk.chunk_id)] = MATURITY_DEGRADED
                    telemetry.record_cache_store_skipped_degraded(tenant_id)
                    if pacer is not None:
                        pacer.record_degraded_outcome(tenant_id, reason_code, latency_ms)
                else:
                    maturity[str(chunk.chunk_id)] = MATURITY_ENRICHED
                    window_representations[cache_key] = representation
                    if pacer is not None:
                        pacer.record_effective_inference(tenant_id, latency_ms)
                    if self._visual_cache is not None:
                        try:
                            self._visual_cache.put(cache_key, representation)
                        except Exception:
                            telemetry.record_cache_store_failure(tenant_id)
                            logger.warning(
                                "VISUAL_ENRICHMENT_CACHE | action=store_failed | reason=cache_error"
                            )
                result_chunk = apply_visual_enrichment(chunk, representation)
                logger.info(
                    "VISUAL_ENRICHMENT | kind=%s | source=vlm | action=%s | reason=%s | "
                    "elapsed_ms=%.1f | vlm_ms=%.1f | queue_ms=%.1f | role_ms=%.1f | "
                    "transport_ms=%.1f | residual_ms=%.1f",
                    plan.visual_kind.value,
                    "degraded" if degraded else "enriched",
                    reason_code,
                    latency_ms,
                    vlm_ms,
                    queue_ms,
                    role_ms,
                    transport_ms,
                    residual_ms,
                )
                enriched.append(result_chunk)
                if tripped:
                    logger.warning(
                        "VISUAL_ENRICHMENT | action=aborted | reason=sustained_vlm_unavailable | "
                        "scope=batch"
                    )
                    raise LLMInferenceError(SAFE_ABORT_MESSAGE)
            except LLMInferenceError:
                raise
            except Exception:
                telemetry.record_eligible_skip(tenant_id, VisualSkipReason.UNEXPECTED_ERROR.value)
                logger.warning(
                    "VISUAL_ENRICHMENT | kind=%s | action=skipped | reason=unexpected_error | "
                    "elapsed_ms=%.1f",
                    plan.visual_kind.value,
                    (time.perf_counter() - call_started) * 1000,
                )
                enriched.append(chunk)

        return enriched, degraded_count, deferred_count, maturity

    def _process_file(
        self,
        path_str: str,
        file_hash: str,
        *,
        guard: VisualEnrichmentGuard,
        telemetry: VisualEnrichmentTelemetry,
        pacer: VisualEnrichmentPacer | None,
        admission: VisualEnrichmentAdmission,
        window_representations: dict[VisualEnrichmentCacheKey, dict[str, object]],
        window_all_chunks: list[ManualChunk],
        committed_ids: frozenset[str] = frozenset(),
    ) -> FileProcessingOutcome:
        images_count = 0
        try:
            extraction_started = time.perf_counter()
            chunks = self._extractor.extract_chunks(path_str, file_hash=file_hash)
            extraction_seconds = time.perf_counter() - extraction_started
            resumed_units = 0
            if committed_ids:
                pending = [chunk for chunk in chunks if str(chunk.chunk_id) not in committed_ids]
                resumed_units = len(chunks) - len(pending)
                chunks = pending
            # Only units still in flight may own freshly derived artifacts;
            # committed derivatives stay referenced by the vector store.
            window_all_chunks.extend(chunks)
            enrichment_started = time.perf_counter()
            chunks, window_degraded, window_deferred, maturity = self._enrich_visual_chunks(
                chunks,
                guard=guard,
                telemetry=telemetry,
                pacer=pacer,
                admission=admission,
                window_representations=window_representations,
            )
            enrichment_seconds = time.perf_counter() - enrichment_started
            for c in chunks:
                try:
                    if not c.is_visual:
                        continue
                    img_paths = c.metadata.get("image_paths")
                    if img_paths and isinstance(img_paths, str):
                        images_count += len([p for p in img_paths.split("|") if p])
                except Exception as exc:
                    logger.warning("IMG_COUNT | action=skipped | error_type=%s", type(exc).__name__)
            return FileProcessingOutcome(
                path=path_str,
                chunks=chunks,
                chunk_count=len(chunks),
                images_count=images_count,
                degraded_count=window_degraded,
                deferred_count=window_deferred,
                resumed_units=resumed_units,
                extraction_seconds=extraction_seconds,
                enrichment_seconds=enrichment_seconds,
                maturity=maturity,
            )
        except Exception as e:
            logger.error(
                "INGEST_ERROR | source=opaque | error_type=%s",
                type(e).__name__,
            )
            raise

    def _assert_vlm_roles_available(self) -> None:
        if (
            self._llm_engine is None
            or not self._settings.ingest_vlm_enrichment_enabled
            or bool(getattr(self._settings, "ingest_deferred_visual_enrichment_enabled", False))
        ):
            return
        try:
            status = self._llm_engine.check_role_availability()
        except Exception as exc:
            logger.warning(
                "INGEST_PREFLIGHT | action=blocked | reason=role_check_failed | error_type=%s",
                type(exc).__name__,
            )
            raise LLMInferenceError(
                "Ingesta bloqueada: no se pudo verificar la disponibilidad de los roles de "
                "texto y visión requeridos para el enriquecimiento visual."
            ) from exc

        if not status.all_available:
            unavailable: list[str] = []
            if not status.text.available:
                unavailable.append("texto")
            if not status.vision.available:
                unavailable.append("visión")
            roles = " y ".join(unavailable) if unavailable else "texto y visión"
            logger.warning(
                "INGEST_PREFLIGHT | action=blocked | reason=roles_unavailable | "
                "text=%s | vision=%s",
                status.text.reason.value,
                status.vision.reason.value,
            )
            raise LLMInferenceError(
                "Ingesta bloqueada: "
                f"rol(es) no disponible(s) ({roles}) para enriquecimiento VLM. "
                "Verifica el servicio local de modelos antes de reintentar la ingesta."
            )

    def execute(
        self,
        request: IngestionRequestDTO,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> IngestionResultDTO:
        failed_files: list[str] = []
        total_files = len(request.file_paths)
        indexed_chunks = 0
        total_images = 0
        controlled_exceptions = 0
        start_time = time.perf_counter()
        extract_seconds = 0.0
        extract_base_seconds = 0.0
        enrich_seconds = 0.0
        embed_seconds = 0.0
        upsert_seconds = 0.0
        checkpoint_seconds = 0.0
        telemetry_seconds = 0.0
        resumed_units = 0
        sub_batches_committed = 0
        sub_batches_failed = 0
        sub_batches_quarantined = 0
        windows_quarantined_count = 0
        visual_degraded_total = 0
        visual_deferred_total = 0
        quarantined_visual_units = 0
        completion_state = "partial"
        retention_state = "none"
        integrity_state = INTEGRITY_OK
        accounting = ACCOUNTING_SQUARE
        visual_coverage = VISUAL_COVERAGE_COMPLETE
        projection: CatalogProjection = decide_catalog_projection(integrity_state, accounting, 0, 0)
        embedded_chars = 0
        lock = Lock()
        tenant_id = str(getattr(self._settings, "tenant_id", "default"))
        guard = self._visual_guard if self._visual_guard is not None else VisualEnrichmentGuard()
        pacer = self._visual_pacer if self._visual_pacer is not None else self._build_pacer()
        admission = self._visual_admission
        run_id = admission.run_id if admission is not None else ""
        manifest: IngestionRunManifest | None = None
        resume = ResumePlan()
        pacer.start_batch(tenant_id)
        telemetry = VisualEnrichmentTelemetry()
        reference_inference_ms = self._reference_inference_ms.get(tenant_id, 0.0)

        all_chunks: list[ManualChunk] = []
        quarantined_chunks: list[ManualChunk] = []
        confirmed_chunks: list[ManualChunk] = []
        file_success: dict[str, bool] = {}

        if total_files == 0:
            return IngestionResultDTO(
                documents_processed=0,
                chunks_indexed=0,
                skipped_duplicates=0,
                failed_files=tuple(failed_files),
                duration_seconds=time.perf_counter() - start_time,
            )

        valid_paths: list[str] = []
        for p in request.file_paths:
            try:
                pstr = str(p)
                if not pstr:
                    controlled_exceptions += 1
                    failed_files.append(pstr)
                    continue
                if not os.path.exists(pstr):
                    logger.warning("INGEST_SKIP | action=missing | source=opaque")
                    controlled_exceptions += 1
                    failed_files.append(pstr)
                    continue
                if not os.path.isfile(pstr):
                    logger.warning("INGEST_SKIP | action=not_a_file | source=opaque")
                    controlled_exceptions += 1
                    failed_files.append(pstr)
                    continue
                valid_paths.append(pstr)
            except Exception as exc:
                logger.warning(
                    "INGEST_SKIP | action=invalid_path | error_type=%s",
                    type(exc).__name__,
                )
                controlled_exceptions += 1
                continue

        total_files = len(valid_paths)
        if total_files == 0:
            return IngestionResultDTO(
                documents_processed=0,
                chunks_indexed=0,
                skipped_duplicates=0,
                failed_files=tuple(sorted(set(failed_files))),
                duration_seconds=time.perf_counter() - start_time,
            )

        self._assert_vlm_roles_available()

        skipped_duplicates = 0
        paths_to_process: list[str] = []
        file_hashes: dict[str, str] = {}

        for pstr in valid_paths:
            try:
                file_hashes[pstr] = compute_file_sha256(pstr)
            except OSError as exc:
                logger.warning("INGEST_HASH | action=failed | error_type=%s", type(exc).__name__)
                controlled_exceptions += 1
                failed_files.append(pstr)

        if self._manifest_store is not None and file_hashes:
            content_hashes = tuple(sorted(set(file_hashes.values())))
            policy_version = enrichment_policy.VLM_ENRICHMENT_POLICY_VERSION
            transform_version = str(enrichment_policy.VISUAL_TRANSFORM_VERSION)
            base_run_id = build_run_id(
                tenant_id,
                content_hashes,
                policy_version=policy_version,
                transform_version=transform_version,
            )
            run_id = admission.run_id if admission is not None else base_run_id
            expected_digest = compute_source_digest(content_hashes)
            try:
                manifest = self._manifest_store.load(tenant_id, run_id)
            except PersistenceIntegrityError:
                logger.warning("INGEST_MANIFEST | action=quarantined | reason=corrupt_state")
                manifest = None
            if manifest is not None and (
                manifest.terminal_state == RUN_QUARANTINED
                or manifest.header.source_digest != expected_digest
                or manifest.header.policy_version != policy_version
                or manifest.header.transform_version != transform_version
            ):
                logger.warning(
                    "INGEST_MANIFEST | action=quarantined | reason=%s",
                    "terminal" if manifest.terminal_state == RUN_QUARANTINED else "identity",
                )
                manifest = None
                run_id = f"{base_run_id}-q{uuid.uuid4().hex[:6]}"
            if manifest is not None:
                report = (
                    self._integrity_verifier.verify(manifest)
                    if self._integrity_verifier is not None
                    else verify_manifest(manifest)
                )
                if not report.is_valid:
                    logger.warning("INGEST_MANIFEST | action=quarantined | reason=%s", report.state)
                    try:
                        self._manifest_store.close_run(tenant_id, run_id, RUN_QUARANTINED)
                    except Exception as exc:
                        logger.warning(
                            "INGEST_MANIFEST | action=close_failed | error_type=%s",
                            type(exc).__name__,
                        )
                    manifest = None
                    run_id = f"{base_run_id}-q{uuid.uuid4().hex[:6]}"
            if manifest is None:
                header = ManifestHeader(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    source_digest=expected_digest,
                    policy_version=policy_version,
                    transform_version=transform_version,
                )
                self._manifest_store.save_header(header)
                manifest = IngestionRunManifest(header=header)
                logger.info("INGEST_MANIFEST | action=started | records=0")
            else:
                logger.info(
                    "INGEST_MANIFEST | action=loaded | terminal=%s | records=%d",
                    manifest.terminal_state or "none",
                    len(manifest.latest_records()),
                )
            resume = plan_resume(manifest)
            logger.info(
                "INGEST_MANIFEST | action=resumed | windows=%d | committed_units=%d "
                "| quarantined_windows=%d | retry_targets=%d",
                len(resume.windows),
                len(resume.committed_chunk_ids),
                len(resume.quarantined_windows),
                sum(len(window.retry_targets) for window in resume.windows),
            )

        if admission is None:
            admission = VisualEnrichmentAdmission(run_id=run_id or None)
        run_id = admission.run_id
        requires_resume = manifest is not None and any(
            window.state != WINDOW_COMMITTED for window in manifest.windows()
        )

        seen_hashes: set[str] = set()
        for pstr in valid_paths:
            file_hash = file_hashes.get(pstr)
            if file_hash is None:
                continue
            if file_hash in seen_hashes:
                skipped_duplicates += 1
                logger.info("INGEST_SKIP | action=duplicate_in_request")
                continue
            seen_hashes.add(file_hash)

            try:
                already_indexed = self._repository.exists_by_file_hash(file_hash)
            except Exception as exc:
                logger.warning(
                    "INGEST_DEDUP | action=check_failed | error_type=%s",
                    type(exc).__name__,
                )
                already_indexed = False

            if already_indexed and not requires_resume:
                skipped_duplicates += 1
                logger.info("INGEST_SKIP | action=already_indexed")
                continue
            paths_to_process.append(pstr)

        total_files = len(paths_to_process)
        if total_files:
            configured_workers, effective_workers, worker_source = self._worker_plan()
            max_workers = min(effective_workers, total_files)
            logger.info(
                "INGEST_CONFIG | max_workers=%d | configured=%d | effective=%d | "
                "source=%s | vlm_enabled=%s | deferred=%s",
                max_workers,
                configured_workers,
                effective_workers,
                worker_source,
                str(self._settings.ingest_vlm_enrichment_enabled).lower(),
                str(
                    getattr(self._settings, "ingest_deferred_visual_enrichment_enabled", False)
                ).lower(),
            )
            window_size = max(1, int(getattr(self._settings, "ingestion_batch_size_extended", 10)))
            windows = (len(paths_to_process) + window_size - 1) // window_size
            diagnostics = bool(getattr(self._settings, "ingest_diagnostics_enabled", False))
            extract_started = time.perf_counter()
            window_chunks: list[ManualChunk] = []
            window_degraded = 0
            try:
                for window_index in range(windows):
                    window_id = f"{run_id}-w{window_index}"
                    admission.start_window(window_id)
                    window_paths = paths_to_process[
                        window_index * window_size : (window_index + 1) * window_size
                    ]
                    window_workers = min(self._effective_max_workers(), len(window_paths))
                    window_chunks = []
                    window_degraded = 0
                    window_deferred = 0
                    window_maturity: dict[str, str] = {}
                    window_representations: dict[VisualEnrichmentCacheKey, dict[str, object]] = {}
                    window_all_chunks: list[ManualChunk] = []
                    with ThreadPoolExecutor(max_workers=window_workers) as executor:
                        futures = {
                            executor.submit(
                                self._process_file,
                                p,
                                file_hashes[p],
                                guard=guard,
                                telemetry=telemetry,
                                pacer=pacer,
                                admission=admission,
                                window_representations=window_representations,
                                window_all_chunks=window_all_chunks,
                                committed_ids=resume.committed_chunk_ids,
                            ): p
                            for p in window_paths
                        }
                        for fut in as_completed(futures):
                            path_str = futures[fut]
                            try:
                                outcome = fut.result()
                                with lock:
                                    file_success[outcome.path] = True
                                    window_chunks.extend(outcome.chunks)
                                    all_chunks.extend(outcome.chunks)
                                    total_images += outcome.images_count
                                    window_degraded += outcome.degraded_count
                                    window_deferred += outcome.deferred_count
                                    extract_base_seconds += outcome.extraction_seconds
                                    enrich_seconds += outcome.enrichment_seconds
                                    resumed_units += outcome.resumed_units
                                    window_maturity.update(outcome.maturity)
                                logger.info(
                                    "INGEST_EXTRACT | source=opaque | chunks=%d",
                                    outcome.chunk_count,
                                )
                            except LLMInferenceError:
                                for pending in futures:
                                    pending.cancel()
                                raise
                            except Exception:
                                with lock:
                                    file_success[path_str] = False
                                    failed_files.append(path_str)
                                    controlled_exceptions += 1
                                continue

                    if diagnostics:
                        logger.info(
                            "VISUAL_ENRICHMENT_DIAG | run_id=%s | window_id=%s | "
                            "window_index=%d | dispatch_unique=%d | degraded=%d",
                            run_id,
                            window_id,
                            window_index,
                            admission.dispatch_count(window_id),
                            window_degraded,
                        )

                    visual_degraded_total += window_degraded
                    visual_deferred_total += window_deferred
                    degraded_chunks = [
                        c
                        for c in window_chunks
                        if window_maturity.get(str(c.chunk_id)) == MATURITY_DEGRADED
                    ]
                    base_chunks = [
                        c
                        for c in window_chunks
                        if window_maturity.get(str(c.chunk_id)) != MATURITY_DEGRADED
                    ]
                    # Window-local isolation (INV-A5 v2): never compare a global
                    # degraded count against a single window. Degraded visual units
                    # are retained; the base lane commits atomic sub-batches.
                    window_plan = decide_base_visual_commit(
                        len(window_chunks), len(degraded_chunks)
                    )
                    quarantined_chunks.extend(degraded_chunks)
                    if not window_plan.commit_base:
                        telemetry.record_window_quarantined(tenant_id)
                        windows_quarantined_count += 1
                        quarantined_visual_units += sum(1 for c in window_chunks if c.is_visual)
                        continue
                    if degraded_chunks:
                        telemetry.record_window_partial(tenant_id)

                    confirmed_chunks.extend(base_chunks)
                    commit, manifest = self._commit_window(
                        base_chunks,
                        window_maturity,
                        telemetry,
                        tenant_id,
                        run_id,
                        window_index,
                        windows,
                        resume=resume.for_window(window_index),
                        manifest=manifest,
                    )
                    indexed_chunks += commit.indexed
                    embed_seconds += commit.embed_seconds
                    upsert_seconds += commit.upsert_seconds
                    checkpoint_seconds += commit.checkpoint_seconds
                    sub_batches_committed += commit.sub_batches_committed
                    sub_batches_failed += commit.sub_batches_failed
                    sub_batches_quarantined += commit.sub_batches_quarantined
                    embedded_chars += sum(len(c.embedding_input) for c in base_chunks)
                    if progress_callback:
                        progress_callback(
                            min(((window_index + 1) / windows) * 0.99, 0.99),
                            f"Ventana {window_index + 1}/{windows} persistida.",
                        )
            except LLMInferenceError:
                abort_integrity = self._verify_integrity(manifest)
                abort_evidence = self._completion_evidence(
                    manifest,
                    tenant_id=tenant_id,
                    run_closed=False,
                    persisted_units=indexed_chunks,
                    sub_batches_failed=sub_batches_failed,
                    sub_batches_quarantined=sub_batches_quarantined,
                    windows_quarantined=windows_quarantined_count,
                    integrity_state=abort_integrity,
                    aborted=True,
                )
                abort_state = decide_completion(abort_evidence)
                abort_retention = decide_retention(
                    abort_state,
                    cleanup_enabled=bool(
                        getattr(self._settings, "ingest_artifact_cleanup_enabled", True)
                    ),
                )
                self._retain_artifacts(
                    tenant_id,
                    window_all_chunks + quarantined_chunks + all_chunks,
                    telemetry,
                    protected=self._protected_chunks(manifest, confirmed_chunks, all_chunks),
                    reason_code=abort_retention,
                )
                abort_accounting = telemetry.accounting_state(tenant_id)
                abort_projection = decide_catalog_projection(
                    abort_integrity,
                    abort_accounting,
                    sub_batches_committed,
                    indexed_chunks,
                    quarantined_windows=windows_quarantined_count,
                    aborted=True,
                )
                abort_coverage = decide_visual_coverage(
                    visual_units=sum(1 for c in all_chunks if c.is_visual),
                    degraded_retained=visual_degraded_total,
                    deferred_pending=visual_deferred_total,
                    quarantined_units=0,
                )
                summary_started = time.perf_counter()
                logger.info(
                    telemetry.render_summary(
                        tenant_id,
                        action=abort_state,
                        elapsed_ms=(time.perf_counter() - extract_started) * 1000,
                        reference_inference_ms=reference_inference_ms,
                        windows=windows,
                        window_size=window_size,
                        run_id=run_id,
                        baseline=pacer.baseline_status(tenant_id),
                        completion_state=abort_state,
                        retention_state=abort_retention,
                        windows_open=abort_evidence.windows_open,
                        catalog=abort_projection.projection_state,
                        reason_code=abort_projection.reason_code,
                        visual_coverage=abort_coverage,
                    )
                )
                telemetry_seconds += time.perf_counter() - summary_started
                if manifest is not None:
                    logger.info("INGEST_MANIFEST | action=left_open | reason=aborted")
                raise
            integrity_state = self._verify_integrity(manifest)
            if integrity_state != INTEGRITY_OK:
                logger.warning(
                    "INGEST_MANIFEST | action=integrity_failed | reason=%s",
                    integrity_state,
                )
            cleanup_enabled = bool(getattr(self._settings, "ingest_artifact_cleanup_enabled", True))
            has_quarantine = (
                integrity_state != INTEGRITY_OK
                or sub_batches_quarantined > 0
                or windows_quarantined_count > 0
            )
            visual_incomplete = visual_degraded_total > 0 or visual_deferred_total > 0
            run_closed = False
            if manifest is not None and self._manifest_store is not None:
                if has_quarantine:
                    try:
                        self._manifest_store.close_run(tenant_id, run_id, RUN_QUARANTINED)
                    except Exception as exc:
                        logger.warning(
                            "INGEST_MANIFEST | action=close_failed | error_type=%s",
                            type(exc).__name__,
                        )
                elif sub_batches_failed == 0 and not visual_incomplete:
                    try:
                        self._manifest_store.close_run(tenant_id, run_id, RUN_COMPLETED)
                        run_closed = True
                    except Exception as exc:
                        logger.warning(
                            "INGEST_MANIFEST | action=close_failed | error_type=%s",
                            type(exc).__name__,
                        )
                else:
                    logger.info(
                        "INGEST_MANIFEST | action=left_open | reason=%s "
                        "| failed=%d | quarantined=%d",
                        "visual_incomplete" if visual_incomplete else "uncommitted_units",
                        sub_batches_failed,
                        sub_batches_quarantined,
                    )

            evidence = self._completion_evidence(
                manifest,
                tenant_id=tenant_id,
                run_closed=run_closed,
                persisted_units=indexed_chunks,
                sub_batches_failed=sub_batches_failed,
                sub_batches_quarantined=sub_batches_quarantined,
                windows_quarantined=windows_quarantined_count,
                integrity_state=integrity_state,
            )
            completion_state = decide_completion(evidence)
            retention_state = decide_retention(completion_state, cleanup_enabled=cleanup_enabled)
            visual_chunks_count = sum(1 for c in all_chunks if c.is_visual)
            accounting = telemetry.accounting_state(tenant_id)
            projection = decide_catalog_projection(
                integrity_state,
                accounting,
                sub_batches_committed,
                indexed_chunks,
                quarantined_windows=windows_quarantined_count,
            )
            visual_coverage = decide_visual_coverage(
                visual_units=visual_chunks_count,
                degraded_retained=visual_degraded_total,
                deferred_pending=visual_deferred_total,
                quarantined_units=quarantined_visual_units,
            )
            protected = self._protected_chunks(manifest, confirmed_chunks, all_chunks)
            if retention_state == RETENTION_CLEANED and not self._cleanup_artifacts(
                tenant_id, all_chunks, telemetry, protected=protected
            ):
                retention_state = RETENTION_CLEANUP_FAILED
            if retention_state != RETENTION_CLEANED:
                self._retain_artifacts(
                    tenant_id,
                    all_chunks + quarantined_chunks,
                    telemetry,
                    protected=protected,
                    reason_code=retention_state,
                )
            summary_started = time.perf_counter()
            logger.info(
                telemetry.render_summary(
                    tenant_id,
                    action=completion_state,
                    elapsed_ms=(time.perf_counter() - extract_started) * 1000,
                    reference_inference_ms=reference_inference_ms,
                    windows=windows,
                    window_size=window_size,
                    run_id=run_id,
                    baseline=pacer.baseline_status(tenant_id),
                    completion_state=completion_state,
                    retention_state=retention_state,
                    windows_open=evidence.windows_open,
                    catalog=projection.projection_state,
                    reason_code=projection.reason_code,
                    visual_coverage=visual_coverage,
                )
            )
            telemetry_seconds += time.perf_counter() - summary_started
            observed = telemetry.effective_inference_ms(tenant_id)
            if observed is not None:
                self._reference_inference_ms[tenant_id] = observed
            extract_seconds = time.perf_counter() - extract_started

        visual_chunks = sum(1 for chunk in all_chunks if chunk.is_visual)

        if progress_callback:
            progress_callback(1.0, "Persistencia completada.")

        documents_processed = sum(1 for v in file_success.values() if v)
        duration_seconds = time.perf_counter() - start_time
        logger.info(
            "INGEST_METRICS | total_s=%.3f | extract_s=%.3f | extract_base_s=%.3f "
            "| enrich_s=%.3f | reindex_s=%.3f | embed_s=%.3f | upsert_s=%.3f "
            "| checkpoint_s=%.3f | telemetry_s=%.3f | resumed_units=%d "
            "| sub_batches_committed=%d | sub_batches_failed=%d | sub_batches_quarantined=%d "
            "| files_ok=%d | files_fail=%d | skipped_duplicates=%d | chunks=%d | visuals=%d "
            "| images=%d | embedded_chars=%d | micro_batch_size=%d | embed_batch_size=%d "
            "| exceptions=%d",
            duration_seconds,
            extract_seconds,
            extract_base_seconds,
            enrich_seconds,
            embed_seconds + upsert_seconds,
            embed_seconds,
            upsert_seconds,
            checkpoint_seconds,
            telemetry_seconds,
            resumed_units,
            sub_batches_committed,
            sub_batches_failed,
            sub_batches_quarantined,
            documents_processed,
            len(failed_files),
            skipped_duplicates,
            indexed_chunks,
            visual_chunks,
            total_images,
            embedded_chars,
            MICRO_BATCH_SIZE,
            self._settings.embedding_batch_size,
            controlled_exceptions,
        )

        return IngestionResultDTO(
            documents_processed=documents_processed,
            chunks_indexed=indexed_chunks,
            skipped_duplicates=skipped_duplicates,
            failed_files=tuple(sorted(set(failed_files))),
            duration_seconds=duration_seconds,
            tenant_id=tenant_id,
            run_id=run_id,
            completion_state=completion_state,
            retention_state=retention_state,
            integrity_state=integrity_state,
            accounting=accounting,
            sub_batches_committed=sub_batches_committed,
            visual_degraded=visual_degraded_total,
            visual_deferred=visual_deferred_total,
            visual_coverage=visual_coverage,
            projection_state=projection.projection_state,
            reason_code=projection.reason_code,
        )
