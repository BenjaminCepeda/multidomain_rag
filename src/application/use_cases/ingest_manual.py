# Spec anchor: [[spec-multimodal-flows]] §8.5/§8.6 · [[spec-technical-debt]]
# Contract: [[spec-contracts-schemas]] §10.7
# src/application/use_cases/ingest_manual.py
import logging
import os
import time
from collections import Counter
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
from src.domain.services.visual_enrichment_policy import (
    VisualSkipReason,
    plan_visual_enrichment,
)
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

MICRO_BATCH_SIZE = 250


def _render_counts(counters: Counter[str]) -> str:
    """Render closed reason codes in stable order without any raw metadata."""
    return ",".join(f"{reason}:{count}" for reason, count in sorted(counters.items())) or "none"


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
    ) -> None:
        self._extractor: IDocumentExtractor = extractor
        self._repository: IVectorRepository = repository
        self._embedding: IEmbeddingService = embedding
        self._settings = settings or Settings()
        self._max_workers = int(getattr(self._settings, "ingest_max_workers", 4))
        self._llm_engine = llm_engine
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

    def _enrich_visual_chunks(self, chunks: list[ManualChunk]) -> list[ManualChunk]:
        """Enrich eligible visual chunks using the pure domain policy.

        Degradation and surrounding context are telemetry only: they never decide
        whether the VLM is called. Eligibility is a single deterministic rule
        owned by ``visual_enrichment_policy``.
        """
        if self._llm_engine is None or not self._settings.ingest_vlm_enrichment_enabled:
            return chunks

        enriched: list[ManualChunk] = []
        started = time.perf_counter()
        skipped: Counter[str] = Counter()
        degrade_reasons: Counter[str] = Counter()
        enriched_count = 0
        degraded_count = 0
        pre_degraded_count = 0
        no_context_count = 0
        consecutive_unavailable = 0
        max_consecutive_unavailable = 2
        cache_hits = 0
        cache_misses = 0
        cache_store_skipped_degraded = 0
        cache_lookup_failures = 0
        cache_store_failures = 0

        for chunk in chunks:
            plan = plan_visual_enrichment(chunk)
            if plan.pre_degraded:
                pre_degraded_count += 1
            if not plan.has_context:
                no_context_count += 1

            if not plan.eligible or plan.asset is None or plan.visual_kind is None:
                reason = plan.skip_reason or VisualSkipReason.UNEXPECTED_ERROR
                skipped[reason.value] += 1
                enriched.append(chunk)
                continue

            asset_path = plan.asset.path
            if not os.path.isfile(asset_path):
                skipped[VisualSkipReason.ASSET_MISSING.value] += 1
                enriched.append(chunk)
                continue

            call_started = time.perf_counter()
            cache_key: VisualEnrichmentCacheKey | None = None
            cached: dict[str, object] | None = None
            if self._visual_cache is not None and plan.visual_kind is not None:
                try:
                    cache_key = VisualEnrichmentCacheKey(
                        tenant_id=str(getattr(self._settings, "tenant_id", "default")),
                        asset_sha256=compute_file_sha256(asset_path),
                        policy_version=enrichment_policy.VLM_ENRICHMENT_POLICY_VERSION,
                        transform_version=enrichment_policy.VISUAL_TRANSFORM_VERSION,
                        visual_kind=plan.visual_kind.value,
                    )
                    cached = self._visual_cache.get(cache_key)
                except Exception:
                    cache_lookup_failures += 1
                    cache_misses += 1
                    logger.warning(
                        "VISUAL_ENRICHMENT_CACHE | action=lookup_failed | reason=cache_error"
                    )
                else:
                    if cached is not None:
                        cache_hits += 1
                    else:
                        cache_misses += 1
            else:
                cache_misses += 1

            try:
                if cached is not None:
                    representation = cached
                else:
                    representation = enrich_visual_representation(
                        llm_engine=self._llm_engine,
                        image_path=asset_path,
                        visual_kind=plan.visual_kind,
                        image_title=str(chunk.metadata.get("image_title", "")),
                        context_window=str(chunk.metadata.get("surrounding_text_context", "")),
                    )
                    degraded_rep = bool(representation.get("degraded", False))
                    if degraded_rep:
                        cache_store_skipped_degraded += 1
                    elif self._visual_cache is not None and cache_key is not None:
                        try:
                            self._visual_cache.put(cache_key, representation)
                        except Exception:
                            cache_store_failures += 1
                            logger.warning(
                                "VISUAL_ENRICHMENT_CACHE | action=store_failed | reason=cache_error"
                            )
                result_chunk = apply_visual_enrichment(chunk, representation)
                degraded = bool(representation.get("degraded", False))
                reason_code = (
                    str(representation.get("degradation_reason") or "vlm_error")
                    if degraded
                    else "none"
                )
                if degraded:
                    degraded_count += 1
                    degrade_reasons[reason_code] += 1
                    if reason_code in {"vlm_unavailable", "vlm_timeout", "vision_unsupported"}:
                        consecutive_unavailable += 1
                    else:
                        consecutive_unavailable = 0
                else:
                    enriched_count += 1
                    consecutive_unavailable = 0
                logger.info(
                    "VISUAL_ENRICHMENT | kind=%s | action=%s | reason=%s | elapsed_ms=%.1f",
                    plan.visual_kind.value,
                    "degraded" if degraded else "enriched",
                    reason_code,
                    (time.perf_counter() - call_started) * 1000,
                )
                enriched.append(result_chunk)
                if consecutive_unavailable >= max_consecutive_unavailable:
                    logger.warning(
                        "VISUAL_ENRICHMENT | action=aborted | reason=sustained_vlm_unavailable | "
                        "consecutive=%d",
                        consecutive_unavailable,
                    )
                    raise LLMInferenceError(
                        "Ingesta bloqueada: el servicio de visión no está disponible de forma "
                        "sostenida durante el enriquecimiento VLM. No se indexó un corpus "
                        "parcialmente enriquecido."
                    )
            except LLMInferenceError:
                raise
            except Exception:
                skipped[VisualSkipReason.UNEXPECTED_ERROR.value] += 1
                logger.warning(
                    "VISUAL_ENRICHMENT | kind=%s | action=skipped | reason=unexpected_error | "
                    "elapsed_ms=%.1f",
                    plan.visual_kind.value,
                    (time.perf_counter() - call_started) * 1000,
                )
                enriched.append(chunk)

        logger.info(
            "VISUAL_ENRICHMENT_SUMMARY | chunks=%d | eligible=%d | enriched=%d | "
            "degraded=%d | omitted=%d | reasons=%s | degrade_reasons=%s | "
            "pre_degraded=%d | no_context=%d | cache_hits=%d | cache_misses=%d | "
            "cache_store_skipped_degraded=%d | cache_lookup_failures=%d | "
            "cache_store_failures=%d | elapsed_ms=%.1f",
            len(chunks),
            enriched_count + degraded_count,
            enriched_count,
            degraded_count,
            sum(skipped.values()),
            _render_counts(skipped),
            _render_counts(degrade_reasons),
            pre_degraded_count,
            no_context_count,
            cache_hits,
            cache_misses,
            cache_store_skipped_degraded,
            cache_lookup_failures,
            cache_store_failures,
            (time.perf_counter() - started) * 1000,
        )
        return enriched

    def _process_file(
        self, path_str: str, file_hash: str
    ) -> tuple[str, list[ManualChunk], int, int]:
        images_count = 0
        try:
            chunks = self._extractor.extract_chunks(path_str, file_hash=file_hash)
            chunks = self._enrich_visual_chunks(chunks)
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
            extract_started = time.perf_counter()
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {
                    executor.submit(self._process_file, p, file_hashes[p]): p
                    for p in paths_to_process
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
