# Spec anchor: [[spec-multimodal-flows]] · [[spec-phase3-p3b-decoupled-visual]]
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
        self._sub_batch_size = max(1, int(settings.ingestion_sub_batch_size))
        self._limit = max(1, int(settings.ingest_deferred_visual_batch_size))

    def execute(self, tenant_id: str | None = None) -> DeferredVisualEnrichmentResultDTO:
        started = time.perf_counter()
        tenant = tenant_id or self._settings.tenant_id
        pending = self._selector.list_pending(tenant, self._limit)
        if not pending:
            logger.info("VISUAL_DEFERRED_SUMMARY | action=empty | selected=0")
            return DeferredVisualEnrichmentResultDTO(duration_seconds=time.perf_counter() - started)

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
        blocked = False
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
                    if cooldown_reason == COOLDOWN_BUDGET_EXHAUSTED:
                        logger.info("VISUAL_DEFERRED | action=cooldown_exhausted")
                    elif cooldown_reason is not None and cooldown_ms > 0:
                        logger.info(
                            "VISUAL_DEFERRED | action=cooldown | reason=%s | duration_ms=%.1f",
                            cooldown_reason,
                            cooldown_ms,
                        )
                representation = enrich_visual_representation(
                    llm_engine=self._llm,
                    image_path=plan.asset.path,
                    visual_kind=plan.visual_kind,
                    image_title=str(chunk.metadata.get("image_title", "")),
                    context_window=str(chunk.metadata.get("surrounding_text_context", "")),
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
                    logger.info(
                        "VISUAL_DEFERRED | action=degraded | reason=%s | state=pending",
                        reason_code,
                    )
                else:
                    enriched_chunk = apply_visual_enrichment(chunk, representation)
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
            if blocked:
                break

        action = "blocked" if blocked else "partial" if degraded or batches_failed else "completed"
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        logger.info(
            "VISUAL_DEFERRED_SUMMARY | action=%s | selected=%d | enriched=%d | degraded=%d "
            "| promoted=%d | repaired=%d | skipped_committed=%d | batches_committed=%d "
            "| batches_failed=%d | elapsed_ms=%.1f | baseline=%s",
            action,
            len(pending),
            enriched,
            degraded,
            promoted,
            repaired,
            skipped,
            batches_committed,
            batches_failed,
            elapsed_ms,
            self._pacer.baseline_status(tenant) if self._pacer is not None else "disabled",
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
        )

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
