# Spec anchor: [[spec-multimodal-flows]] · [[spec-phase3-p3b-decoupled-visual]]
# Spec anchor: [[spec-phase4-c-visual-role-lifecycle]]
"""Reentrant deferred visual enrichment lane (P3.B).

Runs outside the base ingestion path, selects pending visual units per tenant,
re-indexes only the modified records, promotes their durable state and records
each sub-batch in the P3.A manifest. Failures leave units pending and never
invalidate the base corpus.
"""

from __future__ import annotations

import logging
import os
import time
import uuid

from src.application.dtos.ingestion_dtos import DeferredVisualEnrichmentResultDTO
from src.domain.exceptions.core_errors import PersistenceIntegrityError
from src.domain.models.document import ManualChunk
from src.domain.models.telemetry import LLMCallMetrics
from src.domain.models.visual_contention import (
    CONTENTION_BUDGET_EXHAUSTED,
    CONTENTION_DEFERRED_DEGRADATION,
    CONTENTION_PAUSE_APPLIED,
    CONTENTION_REASON_BUDGET_EXHAUSTED,
    CONTENTION_REASON_VLM_ERROR,
    CONTENTION_VISUAL_SAMPLE,
    DEGRADATION_REASONS,
    ContentionEvent,
    VisualSampleDimensions,
)
from src.domain.models.visual_coverage import (
    VISUAL_STATE_CONSOLIDATED,
    VISUAL_STATE_NOT_APPLICABLE,
)
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.ingestion_manifest import (
    ICheckpointRegistry,
    IManifestIntegrityVerifier,
    IManifestLifecycle,
)
from src.domain.ports.llm_engine import ILLMEngine
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.vision_readiness import IVisionReadinessProvider
from src.domain.ports.visual_contention_metrics import (
    IContentionStateReader,
    IVisualLatencyRecorder,
)
from src.domain.ports.visual_enrichment_ledger import (
    IPendingVisualSelector,
    IVisualStatePromoter,
)
from src.domain.services import visual_enrichment_policy as enrichment_policy
from src.domain.services.hierarchical_persistence import (
    COMMIT_COMMITTED,
    COMMIT_FAILED,
    IngestionRunManifest,
    ManifestHeader,
    ResumePlan,
    SubBatchIdentity,
    SubBatchRecord,
    VisualMaturityLedger,
    build_run_id,
    compute_source_digest,
    plan_resume,
    verify_manifest,
)
from src.domain.services.vision_readiness import evaluate_vision_readiness
from src.domain.services.visual_enrichment import (
    apply_visual_enrichment,
    enrich_visual_representation,
)
from src.domain.services.visual_enrichment_guard import VisualEnrichmentGuard
from src.domain.services.visual_enrichment_pacer import (
    COOLDOWN_BUDGET_EXHAUSTED,
    VisualEnrichmentPacer,
)
from src.domain.services.visual_enrichment_policy import plan_visual_enrichment
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)


class EnrichPendingVisualUseCase:
    """Reentrant VLM lane over units already persisted by base ingestion."""

    def __init__(
        self,
        *,
        selector: IPendingVisualSelector,
        promoter: IVisualStatePromoter,
        repository: IVectorRepository,
        embedding: IEmbeddingService,
        llm_engine: ILLMEngine,
        settings: Settings,
        guard: VisualEnrichmentGuard | None = None,
        pacer: VisualEnrichmentPacer | None = None,
        manifest_store: IManifestLifecycle | None = None,
        checkpoint_registry: ICheckpointRegistry | None = None,
        integrity_verifier: IManifestIntegrityVerifier | None = None,
        latency_recorder: IVisualLatencyRecorder | None = None,
        contention_reader: IContentionStateReader | None = None,
        readiness_provider: IVisionReadinessProvider | None = None,
    ) -> None:
        self._selector = selector
        self._promoter = promoter
        self._repository = repository
        self._embedding = embedding
        self._llm = llm_engine
        self._settings = settings
        self._guard = guard or VisualEnrichmentGuard()
        self._pacer = pacer
        self._manifest_store = manifest_store
        self._checkpoint_registry = checkpoint_registry
        self._integrity_verifier = integrity_verifier
        self._latency_recorder = latency_recorder
        self._contention_reader = contention_reader
        self._readiness_provider = readiness_provider
        self._sub_batch_size = max(1, int(settings.ingestion_sub_batch_size))
        self._limit = max(1, int(settings.ingest_deferred_visual_batch_size))

    def execute(self, tenant_id: str | None = None) -> DeferredVisualEnrichmentResultDTO:
        started = time.perf_counter()
        tenant = tenant_id or self._settings.tenant_id
        pending = self._selector.list_pending(tenant, self._limit)
        if not pending:
            logger.info("VISUAL_DEFERRED_SUMMARY | action=empty | selected=0")
            return DeferredVisualEnrichmentResultDTO(duration_seconds=time.perf_counter() - started)
        if self._readiness_provider is not None:
            decision = evaluate_vision_readiness(
                self._readiness_provider.check_vision_readiness(),
                has_textual_basis=False,
                lane="deferred",
            )
            if not decision.ready:
                logger.info(
                    "VISION_PRECHECK | action=%s | code=%s | precheck_ms=%.1f",
                    decision.outcome,
                    decision.code,
                    decision.precheck_seconds * 1000.0,
                )
                logger.info(
                    "VISUAL_DEFERRED_SUMMARY | action=deferred | code=%s | outcome=%s "
                    "| selected=%d | precheck_ms=%.1f",
                    decision.code,
                    decision.outcome,
                    len(pending),
                    decision.precheck_seconds * 1000.0,
                )
                return DeferredVisualEnrichmentResultDTO(
                    selected=len(pending),
                    duration_seconds=time.perf_counter() - started,
                    degradation_code=decision.code,
                    vision_outcome=decision.outcome,
                )

        manifest, resume = self._load_manifest(tenant)
        committed = resume.committed_chunk_ids
        repaired = 0
        skipped = 0
        remaining: list[ManualChunk] = []
        for chunk in pending:
            chunk_id = str(chunk.chunk_id)
            if chunk_id in committed:
                skipped += 1
                # Crash between re-index and promotion: repair without VLM.
                if self._promote(tenant, chunk_id, VISUAL_STATE_CONSOLIDATED):
                    repaired += 1
                continue
            remaining.append(chunk)

        enriched = 0
        degraded = 0
        promoted = repaired
        batches_committed = 0
        batches_failed = 0
        budget_exhausted = 0
        blocked = False
        budget_blocked = False
        queue_ms = 0.0
        role_ms = 0.0
        transport_ms = 0.0
        inference_ms = 0.0
        pause_ms = 0.0
        persist_ms = 0.0
        head = resume.windows[0] if resume.windows else None
        next_index = head.next_sub_batch_index if head is not None else 0
        attempt = head.attempt if head is not None else 0
        retry_ceiling = max(head.retry_targets) if head is not None and head.retry_targets else None
        for offset, start in enumerate(range(0, len(remaining), self._sub_batch_size)):
            batch = remaining[start : start + self._sub_batch_size]
            if self._guard.is_blocked(tenant):
                blocked = True
                break
            persisted = 0
            effective = 0
            for chunk in batch:
                plan = plan_visual_enrichment(chunk)
                chunk_id = str(chunk.chunk_id)
                context_chars = len(str(chunk.metadata.get("surrounding_text_context", "")))
                if (
                    not plan.eligible
                    or plan.asset is None
                    or plan.visual_kind is None
                    or not os.path.isfile(plan.asset.path)
                ):
                    if self._promote(tenant, chunk_id, VISUAL_STATE_NOT_APPLICABLE):
                        persisted += 1
                        promoted += 1
                    continue
                if self._pacer is not None:
                    cooldown_reason, cooldown_ms = self._pacer.acquire(tenant)
                    spent_ms, budget_ms = self._pacer.budget_usage(tenant)
                    if cooldown_reason == COOLDOWN_BUDGET_EXHAUSTED:
                        budget_exhausted += 1
                        budget_blocked = True
                        self._record_event(
                            tenant,
                            ContentionEvent(
                                kind=CONTENTION_BUDGET_EXHAUSTED,
                                reason=CONTENTION_REASON_BUDGET_EXHAUSTED,
                                budget_ms=budget_ms,
                                spent_ms=spent_ms,
                                dimensions=VisualSampleDimensions(context_chars=context_chars),
                            ),
                        )
                        logger.info("VISUAL_DEFERRED | action=budget_exhausted | state=deferred")
                        break
                    if cooldown_reason is not None and cooldown_ms > 0:
                        pause_ms += cooldown_ms
                        self._record_event(
                            tenant,
                            ContentionEvent(
                                kind=CONTENTION_PAUSE_APPLIED,
                                reason=cooldown_reason,
                                duration_ms=cooldown_ms,
                                budget_ms=budget_ms,
                                spent_ms=spent_ms,
                                dimensions=VisualSampleDimensions(context_chars=context_chars),
                            ),
                        )
                        logger.info(
                            "VISUAL_DEFERRED | action=pause | reason=%s | duration_ms=%.1f",
                            cooldown_reason,
                            cooldown_ms,
                        )
                inference_started = time.perf_counter()
                representation = enrich_visual_representation(
                    llm_engine=self._llm,
                    image_path=plan.asset.path,
                    visual_kind=plan.visual_kind,
                    image_title=str(chunk.metadata.get("image_title", "")),
                    context_window=str(chunk.metadata.get("surrounding_text_context", "")),
                )
                call_ms = (time.perf_counter() - inference_started) * 1000.0
                inference_ms += call_ms
                call_metrics = self._consume_llm_call_metrics()
                if call_metrics is not None:
                    queue_ms += max(0.0, call_metrics.queue_wait_seconds * 1000.0)
                    role_ms += max(0.0, call_metrics.role_activation_seconds * 1000.0)
                    transport_ms += max(0.0, call_metrics.transport_seconds * 1000.0)
                dimensions = self._sample_dimensions(call_metrics, context_chars)
                self._record_event(
                    tenant,
                    ContentionEvent(
                        kind=CONTENTION_VISUAL_SAMPLE,
                        latency_ms=call_ms,
                        baseline_ms=(
                            self._pacer.moving_average(tenant) or 0.0
                            if self._pacer is not None
                            else 0.0
                        ),
                        dimensions=dimensions,
                    ),
                )
                is_degraded = bool(representation.get("degraded", False))
                reason_code = (
                    str(representation.get("degradation_reason") or "vlm_error")
                    if is_degraded
                    else "none"
                )
                tripped = self._guard.record_outcome(tenant, is_degraded, reason_code)
                if is_degraded:
                    degraded += 1
                    spent_ms, budget_ms = (
                        self._pacer.budget_usage(tenant) if self._pacer is not None else (0.0, 0.0)
                    )
                    baseline_ms = (
                        self._pacer.moving_average(tenant) or 0.0
                        if self._pacer is not None
                        else 0.0
                    )
                    self._record_event(
                        tenant,
                        ContentionEvent(
                            kind=CONTENTION_DEFERRED_DEGRADATION,
                            reason=self._contention_reason(reason_code),
                            budget_ms=budget_ms,
                            spent_ms=spent_ms,
                            latency_ms=call_ms,
                            baseline_ms=baseline_ms,
                            dimensions=dimensions,
                        ),
                    )
                    if self._pacer is not None:
                        self._pacer.record_degraded_outcome(tenant, reason_code, call_ms)
                    logger.info(
                        "VISUAL_DEFERRED | action=degraded | reason=%s | state=pending",
                        reason_code,
                    )
                else:
                    enriched_chunk = apply_visual_enrichment(chunk, representation)
                    persist_started = time.perf_counter()
                    try:
                        vectors = self._embedding.embed_chunks([enriched_chunk])
                        self._repository.upsert([enriched_chunk], vectors)
                    except Exception as exc:
                        logger.error(
                            "VISUAL_DEFERRED | action=reindex_failed | error_type=%s",
                            type(exc).__name__,
                        )
                    else:
                        if self._promote(tenant, chunk_id, VISUAL_STATE_CONSOLIDATED):
                            persisted += 1
                            effective += 1
                            enriched += 1
                            promoted += 1
                    persist_ms += (time.perf_counter() - persist_started) * 1000.0
                    if self._pacer is not None:
                        self._pacer.record_effective_inference(tenant, call_ms)
                if tripped:
                    blocked = True
                    break

            record = SubBatchRecord.create(
                identity=SubBatchIdentity(
                    tenant_id=tenant,
                    run_id=manifest.run_id
                    if manifest is not None
                    else self._deferred_run_id(tenant),
                    window_index=0,
                    attempt=attempt,
                    sub_batch_index=next_index + offset,
                ),
                chunk_ids=tuple(str(chunk.chunk_id) for chunk in batch),
                persisted=persisted,
                maturity=VisualMaturityLedger(
                    enriched=effective,
                    plain=persisted - effective,
                    pending=len(batch) - persisted,
                ),
                state=COMMIT_COMMITTED if persisted == len(batch) else COMMIT_FAILED,
                retry_of=retry_ceiling if offset == 0 else None,
            )
            durable = True
            if manifest is not None and self._checkpoint_registry is not None:
                try:
                    if record.state == COMMIT_COMMITTED:
                        self._checkpoint_registry.register(record)
                    elif self._manifest_store is not None:
                        self._manifest_store.append_record(record)
                except Exception as exc:
                    durable = False
                    logger.error(
                        "VISUAL_DEFERRED | action=manifest_append_failed | error_type=%s",
                        type(exc).__name__,
                    )
            if record.state == COMMIT_COMMITTED and durable:
                batches_committed += 1
            else:
                batches_failed += 1
            if blocked or budget_blocked:
                break

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        contention_state = (
            self._contention_reader.snapshot(tenant).state
            if self._contention_reader is not None
            else "n/a"
        )
        if blocked:
            action = "blocked"
        elif budget_blocked:
            action = "budget_exhausted"
        elif degraded or batches_failed:
            action = "partial"
        else:
            action = "completed"
        baseline = self._pacer.baseline_status(tenant) if self._pacer is not None else "n/a"
        logger.info(
            "VISUAL_DEFERRED_SUMMARY | action=%s | selected=%d | enriched=%d | degraded=%d "
            "| promoted=%d | repaired=%d | skipped_committed=%d | batches_committed=%d "
            "| batches_failed=%d | queue_ms=%.1f | role_ms=%.1f | transport_ms=%.1f "
            "| inference_ms=%.1f | pause_ms=%.1f | persist_ms=%.1f | budget_exhausted=%d "
            "| contention_state=%s | baseline=%s | elapsed_ms=%.1f",
            action,
            len(pending),
            enriched,
            degraded,
            promoted,
            repaired,
            skipped,
            batches_committed,
            batches_failed,
            queue_ms,
            role_ms,
            transport_ms,
            inference_ms,
            pause_ms,
            persist_ms,
            budget_exhausted,
            contention_state,
            baseline,
            elapsed_ms,
        )
        return DeferredVisualEnrichmentResultDTO(
            selected=len(pending),
            enriched=enriched,
            degraded=degraded,
            promoted=promoted,
            repaired=repaired,
            skipped_committed=skipped,
            batches_committed=batches_committed,
            batches_failed=batches_failed,
            duration_seconds=time.perf_counter() - started,
            budget_exhausted=budget_exhausted,
            pause_ms=pause_ms,
            transport_ms=transport_ms,
            inference_ms=inference_ms,
            persist_ms=persist_ms,
            contention_state=contention_state,
        )

    def _record_event(self, tenant: str, event: ContentionEvent) -> None:
        if self._latency_recorder is None:
            return
        try:
            self._latency_recorder.record(tenant, event)
        except Exception as exc:
            logger.warning(
                "VISUAL_CONTENTION | action=record_failed | error_type=%s",
                type(exc).__name__,
            )

    @staticmethod
    def _contention_reason(reason_code: str) -> str:
        return reason_code if reason_code in DEGRADATION_REASONS else CONTENTION_REASON_VLM_ERROR

    @staticmethod
    def _sample_dimensions(
        metrics: LLMCallMetrics | None, context_chars: int
    ) -> VisualSampleDimensions:
        if metrics is None:
            return VisualSampleDimensions(context_chars=context_chars)
        image_bytes = max(0, metrics.image_bytes)
        image_pixels = max(0, metrics.image_pixels)
        if (image_bytes == 0) != (image_pixels == 0):
            image_bytes = 0
            image_pixels = 0
        return VisualSampleDimensions(
            image_bytes=image_bytes,
            image_pixels=image_pixels,
            payload_bytes=max(0, metrics.payload_bytes, image_bytes),
            context_chars=context_chars,
            output_tokens=max(0, metrics.output_tokens or 0),
        )

    def _consume_llm_call_metrics(self) -> LLMCallMetrics | None:
        consume = getattr(self._llm, "consume_call_metrics", None)
        if not callable(consume):
            return None
        try:
            metrics: LLMCallMetrics | None = consume()
        except Exception:
            return None
        return metrics

    def _deferred_run_id(self, tenant: str) -> str:
        return build_run_id(
            tenant,
            (),
            policy_version=enrichment_policy.VLM_ENRICHMENT_POLICY_VERSION,
            transform_version=str(enrichment_policy.VISUAL_TRANSFORM_VERSION),
        )

    def _promote(self, tenant: str, chunk_id: str, state: str) -> bool:
        try:
            return self._promoter.promote(tenant, [chunk_id], state) == 1
        except Exception as exc:
            logger.error(
                "VISUAL_DEFERRED | action=promote_failed | error_type=%s", type(exc).__name__
            )
            return False

    def _load_manifest(self, tenant: str) -> tuple[IngestionRunManifest | None, ResumePlan]:
        if self._manifest_store is None:
            return None, ResumePlan()
        run_id = self._deferred_run_id(tenant)
        manifest: IngestionRunManifest | None = None
        try:
            manifest = self._manifest_store.load(tenant, run_id)
        except PersistenceIntegrityError:
            logger.warning("VISUAL_DEFERRED | action=quarantined | reason=corrupt_state")
        if manifest is not None:
            report = (
                self._integrity_verifier.verify(manifest)
                if self._integrity_verifier is not None
                else verify_manifest(manifest)
            )
            if not report.is_valid:
                logger.warning("VISUAL_DEFERRED | action=quarantined | reason=%s", report.state)
                manifest = None
                run_id = f"{run_id}-q{uuid.uuid4().hex[:6]}"
        if manifest is None:
            header = ManifestHeader(
                tenant_id=tenant,
                run_id=run_id,
                source_digest=compute_source_digest(()),
                policy_version=enrichment_policy.VLM_ENRICHMENT_POLICY_VERSION,
                transform_version=str(enrichment_policy.VISUAL_TRANSFORM_VERSION),
            )
            self._manifest_store.save_header(header)
            manifest = IngestionRunManifest(header=header)
        return manifest, plan_resume(manifest)
