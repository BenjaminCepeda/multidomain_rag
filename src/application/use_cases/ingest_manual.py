# Spec anchor: [[spec-multimodal-flows]] §8.5/§8.6/§8.9/§8.10 · [[spec-technical-debt]]
# Contract: [[spec-contracts-schemas]] §10.7/§10.10/§10.11
# src/application/use_cases/ingest_manual.py
import logging
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

from src.application.dtos.ingestion_dtos import IngestionRequestDTO, IngestionResultDTO
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.document import ManualChunk
from src.domain.ports.document_extractor import IDocumentExtractor
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.llm_engine import ILLMEngine
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.visual_enrichment_cache import (
    IVisualEnrichmentCache,
    VisualEnrichmentCacheKey,
)
from src.domain.services import visual_enrichment_policy as enrichment_policy
from src.domain.services.file_fingerprint import compute_file_sha256
from src.domain.services.visual_enrichment import (
    apply_visual_enrichment,
    enrich_visual_representation,
)
from src.domain.services.visual_enrichment_cache import InMemoryVisualEnrichmentCache
from src.domain.services.visual_enrichment_guard import SAFE_ABORT_MESSAGE, VisualEnrichmentGuard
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


class IngestManualUseCase:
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
    ) -> None:
        self._extractor: IDocumentExtractor = extractor
        self._repository: IVectorRepository = repository
        self._embedding: IEmbeddingService = embedding
        self._settings = settings or Settings()
        self._max_workers = int(getattr(self._settings, "ingest_max_workers", 4))
        self._llm_engine = llm_engine
        self._visual_guard = visual_enrichment_guard
        self._visual_pacer = visual_enrichment_pacer
        self._reference_inference_ms: dict[str, float] = {}
        self._visual_cache: IVisualEnrichmentCache | None = (
            visual_enrichment_cache
            if visual_enrichment_cache is not None
            else InMemoryVisualEnrichmentCache()
            if self._settings.visual_enrichment_cache_enabled
            else None
        )

    def _effective_max_workers(self) -> int:
        """Contain VLM contention: one file worker when serialized VLM is active."""
        if self._llm_engine is not None and self._settings.ingest_vlm_enrichment_enabled:
            return 1
        return max(1, self._max_workers)

    def _build_pacer(self) -> VisualEnrichmentPacer:
        """Create the tenant-partitioned adaptive cooldown service from settings."""
        return VisualEnrichmentPacer(
            enabled=bool(getattr(self._settings, "ingest_adaptive_cooldown_enabled", True)),
            window_size=int(getattr(self._settings, "ingest_adaptive_cooldown_window", 5)),
            ratio=float(getattr(self._settings, "ingest_adaptive_cooldown_ratio", 1.5)),
            min_increase_ms=float(
                getattr(self._settings, "ingest_adaptive_cooldown_min_increase_ms", 250.0)
            ),
            base_cooldown_ms=float(
                getattr(self._settings, "ingest_adaptive_cooldown_base_ms", 500.0)
            ),
            max_cooldown_ms=float(
                getattr(self._settings, "ingest_adaptive_cooldown_max_ms", 2000.0)
            ),
            budget_ms=float(getattr(self._settings, "ingest_adaptive_cooldown_budget_ms", 10000.0)),
        )

    def _enrich_visual_chunks(
        self,
        chunks: list[ManualChunk],
        *,
        guard: VisualEnrichmentGuard,
        telemetry: VisualEnrichmentTelemetry,
        pacer: VisualEnrichmentPacer | None,
    ) -> list[ManualChunk]:
        """Enrich eligible visual chunks with reuse, adaptive cooldown and early abort.

        Cache reuse is neutral for both the unavailability streak and the latency
        moving average. The guard is checked before any wait or VLM call, and
        cooldown applies only to cache misses needing effective inference.
        """
        if self._llm_engine is None or not self._settings.ingest_vlm_enrichment_enabled:
            return chunks

        enriched: list[ManualChunk] = []
        tenant_id = str(getattr(self._settings, "tenant_id", "default"))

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

            guard.check_before_inference(tenant_id)

            cache_key: VisualEnrichmentCacheKey | None = None
            cached: dict[str, object] | None = None
            if self._visual_cache is not None:
                try:
                    cache_key = VisualEnrichmentCacheKey(
                        tenant_id=tenant_id,
                        asset_sha256=compute_file_sha256(asset_path),
                        policy_version=enrichment_policy.VLM_ENRICHMENT_POLICY_VERSION,
                        transform_version=enrichment_policy.VISUAL_TRANSFORM_VERSION,
                        visual_kind=plan.visual_kind.value,
                    )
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
                    result_chunk = apply_visual_enrichment(chunk, representation)
                    telemetry.record_reuse(tenant_id, (time.perf_counter() - call_started) * 1000)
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
                degraded = bool(representation.get("degraded", False))
                reason_code = (
                    str(representation.get("degradation_reason") or "vlm_error")
                    if degraded
                    else "none"
                )
                tripped = guard.record_outcome(tenant_id, degraded, reason_code)
                telemetry.record_inference(
                    tenant_id,
                    latency_ms,
                    degraded=degraded,
                    reason_code=reason_code,
                )
                if not degraded and pacer is not None:
                    pacer.record_effective_inference(tenant_id, latency_ms)
                if degraded:
                    telemetry.record_cache_store_skipped_degraded(tenant_id)
                elif self._visual_cache is not None and cache_key is not None:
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
                    "elapsed_ms=%.1f",
                    plan.visual_kind.value,
                    "degraded" if degraded else "enriched",
                    reason_code,
                    latency_ms,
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

        return enriched

    def _process_file(
        self,
        path_str: str,
        file_hash: str,
        *,
        guard: VisualEnrichmentGuard,
        telemetry: VisualEnrichmentTelemetry,
        pacer: VisualEnrichmentPacer | None,
    ) -> tuple[str, list[ManualChunk], int, int]:
        images_count = 0
        try:
            chunks = self._extractor.extract_chunks(path_str, file_hash=file_hash)
            chunks = self._enrich_visual_chunks(
                chunks, guard=guard, telemetry=telemetry, pacer=pacer
            )
            for c in chunks:
                try:
                    if not c.is_visual:
                        continue
                    img_paths = c.metadata.get("image_paths")
                    if img_paths and isinstance(img_paths, str):
                        images_count += len([p for p in img_paths.split("|") if p])
                except Exception as exc:
                    logger.warning("IMG_COUNT | action=skipped | error_type=%s", type(exc).__name__)
            return path_str, chunks, len(chunks), images_count
        except Exception as e:
            logger.error(
                "INGEST_ERROR | source=%s | error_type=%s",
                os.path.basename(path_str),
                type(e).__name__,
            )
            raise

    def _assert_vlm_roles_available(self) -> None:
        if self._llm_engine is None or not self._settings.ingest_vlm_enrichment_enabled:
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
        embed_seconds = 0.0
        upsert_seconds = 0.0
        embedded_chars = 0
        lock = Lock()
        tenant_id = str(getattr(self._settings, "tenant_id", "default"))
        guard = self._visual_guard if self._visual_guard is not None else VisualEnrichmentGuard()
        pacer = self._visual_pacer if self._visual_pacer is not None else self._build_pacer()
        pacer.start_batch(tenant_id)
        telemetry = VisualEnrichmentTelemetry()
        reference_inference_ms = self._reference_inference_ms.get(tenant_id, 0.0)

        all_chunks: list[ManualChunk] = []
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
                    logger.warning(
                        "INGEST_SKIP | action=missing | source=%s",
                        os.path.basename(pstr),
                    )
                    controlled_exceptions += 1
                    failed_files.append(pstr)
                    continue
                if not os.path.isfile(pstr):
                    logger.warning(
                        "INGEST_SKIP | action=not_a_file | source=%s",
                        os.path.basename(pstr),
                    )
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
        seen_hashes: set[str] = set()

        for pstr in valid_paths:
            try:
                file_hash = compute_file_sha256(pstr)
            except OSError as exc:
                logger.warning("INGEST_HASH | action=failed | error_type=%s", type(exc).__name__)
                controlled_exceptions += 1
                failed_files.append(pstr)
                continue

            file_hashes[pstr] = file_hash
            if file_hash in seen_hashes:
                skipped_duplicates += 1
                logger.info(
                    "INGEST_SKIP | action=duplicate_in_request | file_hash=%s",
                    file_hash[:12],
                )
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

            if already_indexed:
                skipped_duplicates += 1
                logger.info(
                    "INGEST_SKIP | action=already_indexed | file_hash=%s",
                    file_hash[:12],
                )
                continue
            paths_to_process.append(pstr)

        total_files = len(paths_to_process)
        if total_files:
            max_workers = min(self._effective_max_workers(), total_files)
            logger.info(
                "INGEST_CONFIG | max_workers=%d (source=settings.ingest_max_workers)",
                max_workers,
            )
            window_size = max(1, int(getattr(self._settings, "ingestion_batch_size_extended", 10)))
            windows = (len(paths_to_process) + window_size - 1) // window_size
            extract_started = time.perf_counter()
            try:
                for window_index in range(windows):
                    window_paths = paths_to_process[
                        window_index * window_size : (window_index + 1) * window_size
                    ]
                    window_workers = min(self._effective_max_workers(), len(window_paths))
                    with ThreadPoolExecutor(max_workers=window_workers) as executor:
                        futures = {
                            executor.submit(
                                self._process_file,
                                p,
                                file_hashes[p],
                                guard=guard,
                                telemetry=telemetry,
                                pacer=pacer,
                            ): p
                            for p in window_paths
                        }
                        for fut in as_completed(futures):
                            path_str = futures[fut]
                            try:
                                path_res, chunks, c_count, i_count = fut.result()
                                with lock:
                                    file_success[path_res] = True
                                    if chunks:
                                        all_chunks.extend(chunks)
                                    total_images += i_count
                                logger.info(
                                    "INGEST_EXTRACT | source=%s | chunks=%d",
                                    os.path.basename(path_res),
                                    c_count,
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
            except LLMInferenceError:
                logger.info(
                    telemetry.render_summary(
                        tenant_id,
                        action="aborted",
                        elapsed_ms=(time.perf_counter() - extract_started) * 1000,
                        reference_inference_ms=reference_inference_ms,
                        windows=windows,
                        window_size=window_size,
                    )
                )
                raise
            logger.info(
                telemetry.render_summary(
                    tenant_id,
                    action="completed",
                    elapsed_ms=(time.perf_counter() - extract_started) * 1000,
                    reference_inference_ms=reference_inference_ms,
                    windows=windows,
                    window_size=window_size,
                )
            )
            observed = telemetry.effective_inference_ms(tenant_id)
            if observed is not None:
                self._reference_inference_ms[tenant_id] = observed
            extract_seconds = time.perf_counter() - extract_started

        visual_chunks = sum(1 for chunk in all_chunks if chunk.is_visual)

        if all_chunks:
            total_chunks = len(all_chunks)
            for start in range(0, total_chunks, MICRO_BATCH_SIZE):
                end = min(start + MICRO_BATCH_SIZE, total_chunks)
                batch = all_chunks[start:end]
                try:
                    embed_started = time.perf_counter()
                    vectors = self._embedding.embed_chunks(batch)
                    embed_seconds += time.perf_counter() - embed_started
                    embedded_chars += sum(len(chunk.embedding_input) for chunk in batch)
                    upsert_started = time.perf_counter()
                    self._repository.upsert(batch, vectors)
                    upsert_seconds += time.perf_counter() - upsert_started
                    indexed_chunks += len(batch)
                    if progress_callback:
                        overall = (end / total_chunks) * 0.99
                        msg = f"Indexando lote {end}/{total_chunks}"
                        progress_callback(min(overall, 0.99), msg)
                except Exception as e:
                    logger.error("INGEST_UPSERT | action=failed | error_type=%s", type(e).__name__)
                    controlled_exceptions += 1
                    continue

        if progress_callback:
            progress_callback(1.0, "Persistencia completada.")

        documents_processed = sum(1 for v in file_success.values() if v)
        duration_seconds = time.perf_counter() - start_time
        logger.info(
            "INGEST_METRICS | total_s=%.3f | extract_s=%.3f | embed_s=%.3f | upsert_s=%.3f "
            "| files_ok=%d | files_fail=%d | skipped_duplicates=%d | chunks=%d | visuals=%d "
            "| images=%d | embedded_chars=%d | micro_batch_size=%d | embed_batch_size=%d "
            "| exceptions=%d",
            duration_seconds,
            extract_seconds,
            embed_seconds,
            upsert_seconds,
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
        )
