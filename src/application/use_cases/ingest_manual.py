# Spec anchor: [[spec-multimodal-flows]] · [[spec-technical-debt]]
# src/application/use_cases/ingest_manual.py
import logging
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

from src.application.dtos.ingestion_dtos import IngestionRequestDTO, IngestionResultDTO
from src.domain.models.document import ManualChunk
from src.domain.models.visual import VisualKind
from src.domain.ports.document_extractor import IDocumentExtractor
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.llm_engine import ILLMEngine
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.services.file_fingerprint import compute_file_sha256
from src.domain.services.visual_enrichment import (
    apply_visual_enrichment,
    enrich_visual_representation,
)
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
    ) -> None:
        self._extractor: IDocumentExtractor = extractor
        self._repository: IVectorRepository = repository
        self._embedding: IEmbeddingService = embedding
        self._settings = settings or Settings()
        self._max_workers = int(getattr(self._settings, "ingest_max_workers", 4))
        self._llm_engine = llm_engine

    def _enrich_visual_chunks(self, chunks: list[ManualChunk]) -> list[ManualChunk]:
        if self._llm_engine is None or not self._settings.ingest_vlm_enrichment_enabled:
            return chunks
        structured = {VisualKind.TABLE.value, VisualKind.FORMULA.value, VisualKind.CHART.value}
        analytic_unknown = {VisualKind.FIGURE.value, VisualKind.UNKNOWN.value}
        skip_kinds = {VisualKind.DECORATIVE.value}
        enriched: list[ManualChunk] = []
        started = time.perf_counter()
        counters = {"enriched": 0, "degraded": 0, "skipped": 0}
        for chunk in chunks:
            if not chunk.is_visual:
                enriched.append(chunk)
                continue
            kind_raw = str(chunk.metadata.get("visual_kind", "")).strip().lower()
            treatment = str(chunk.metadata.get("visual_treatment", "")).strip().lower()
            degraded = bool(chunk.metadata.get("visual_degraded", False))
            surrounding = str(chunk.metadata.get("surrounding_text_context", "")).strip()
            image_path = str(chunk.metadata.get("image_path", "")).strip()
            if (
                kind_raw in skip_kinds
                or treatment == "skip_decorative"
                or kind_raw not in structured | analytic_unknown
                or not image_path
                or not os.path.exists(image_path)
            ):
                counters["skipped"] += 1
                enriched.append(chunk)
                continue

            needs_enrichment = degraded or (kind_raw in analytic_unknown and not surrounding)
            if not needs_enrichment:
                counters["skipped"] += 1
                enriched.append(chunk)
                continue

            try:
                visual_kind = VisualKind(kind_raw)
            except ValueError:
                counters["skipped"] += 1
                enriched.append(chunk)
                continue

            call_started = time.perf_counter()
            try:
                rep = enrich_visual_representation(
                    llm_engine=self._llm_engine,
                    image_path=image_path,
                    visual_kind=visual_kind,
                    image_title=str(chunk.metadata.get("image_title", "")),
                    context_window=surrounding,
                )
                result_chunk = apply_visual_enrichment(chunk, rep)
                if bool(rep.get("degraded", False)):
                    counters["degraded"] += 1
                else:
                    counters["enriched"] += 1
                logger.info(
                    "VISUAL_ENRICHMENT | kind=%s | action=%s | reason=%s | elapsed_ms=%.1f",
                    kind_raw,
                    "degraded" if bool(rep.get("degraded", False)) else "enriched",
                    str(rep.get("degradation_reason") or "none"),
                    (time.perf_counter() - call_started) * 1000,
                )
                enriched.append(result_chunk)
            except Exception as exc:
                counters["skipped"] += 1
                logger.warning(
                    "VISUAL_ENRICHMENT | kind=%s | action=skipped | reason=%s | elapsed_ms=%.1f",
                    kind_raw,
                    type(exc).__name__,
                    (time.perf_counter() - call_started) * 1000,
                )
                enriched.append(chunk)
        logger.info(
            "VISUAL_ENRICHMENT_SUMMARY | chunks=%d | enriched=%d | degraded=%d | "
            "skipped=%d | elapsed_ms=%.1f",
            len(chunks),
            counters["enriched"],
            counters["degraded"],
            counters["skipped"],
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
            max_workers = min(self._max_workers, total_files)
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
