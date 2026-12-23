# Spec anchor: [[spec-multimodal-flows]] §8.5/§8.6 · [[spec-technical-debt]]
# Contract: [[spec-contracts-schemas]] §10.7
# src/application/use_cases/orchestrate_agent.py
import logging
import math
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from src.application.dtos.agent_dtos import (
    InboundPayloadDTO,
    OutboundResponseDTO,
    VisualEvidenceDTO,
)
from src.domain.exceptions.core_errors import DomainBaseError, UnsupportedVisionModelError
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.telemetry import LLMCallMetrics, PhaseTimings, TurnTrace
from src.domain.models.visual import ALLOWED_VISUAL_ASSET_SUFFIXES
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.llm_engine import ILLMEngine
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.visual_enrichment_ledger import IVisualCoverageReader
from src.domain.services.citation_renderer import CitationRenderer
from src.domain.services.visual_coverage import (
    MetadataVisualCoverageReader,
    coverage_annotation,
)
from src.domain.services.visual_embedding import build_visual_embedding_text
from src.domain.services.visual_intent import detect_visual_intent
from src.domain.services.visual_template_filter import (
    TemplateFilterConfig,
    VisualAssetOccurrence,
    plan_visual_gallery,
    query_targets_identity,
)
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

ALLOWED_TOOLS = frozenset({"buscar_manual", "analizar_imagen", "responder_directo"})

VISUAL_INTENT_PAGE_CHUNKS = 3


def _clip_context(text: str, max_chars: int) -> str:
    """Bound one retrieved fragment before it enters the LLM prompt.

    The cut prefers a natural boundary near the limit so a local model does
    not receive a mid-token fragment. Source, page and visual metadata travel
    in the prompt header and are therefore never discarded.
    """
    stripped = text.strip()
    if len(stripped) <= max_chars:
        return stripped

    window = stripped[: max_chars - 1]
    cut = max(
        window.rfind("\n"),
        window.rfind(". "),
        window.rfind("; "),
        window.rfind(" "),
    )
    if cut < max_chars // 2:
        cut = len(window)
    return window[:cut].rstrip() + "…"


class OrchestrateAgentUseCase:
    """Use case coordinating the multimodal agent tools."""

    def __init__(
        self,
        llm_engine: ILLMEngine,
        vector_repo: IVectorRepository,
        embedding: IEmbeddingService,
        settings: Settings,
        coverage_reader: IVisualCoverageReader | None = None,
    ) -> None:
        self._llm: ILLMEngine = llm_engine
        self._repo: IVectorRepository = vector_repo
        self._embedding: IEmbeddingService = embedding
        self._settings = settings
        self._coverage_reader: IVisualCoverageReader = (
            coverage_reader or MetadataVisualCoverageReader()
        )

    def execute(self, payload: InboundPayloadDTO) -> OutboundResponseDTO:
        turn_id = uuid.uuid4().hex
        has_image: bool = payload.image_path is not None
        intent_decision = detect_visual_intent(payload.user_input)
        visual_intent = intent_decision.is_visual
        start_time = time.perf_counter()

        routing_seconds = 0.0
        embedding_seconds = 0.0
        retrieval_seconds = 0.0
        evidence_seconds = 0.0
        prompt_seconds = 0.0
        image_prep_seconds = 0.0
        vision_analysis_seconds = 0.0
        inference_seconds = 0.0
        generation_started_at: float | None = None

        context_chars = 0
        truncated_chunks = 0
        visual_evidence: tuple[VisualEvidenceDTO, ...] = ()
        citation_chunks: list[ManualChunk] = []
        used_tool = "orquestador"
        current_phase = "router"
        router_degraded = False
        vision_degraded = False
        error_code: str | None = None

        try:
            routing_start = time.perf_counter()
            router_metrics: LLMCallMetrics | None = None
            try:
                decision = self._llm.get_orchestrator_decision(payload.user_input, has_image)
                used_tool = (
                    decision.herramienta
                    if decision.herramienta in ALLOWED_TOOLS
                    else "buscar_manual"
                )
            except DomainBaseError as exc:
                # Fail-open: a broken or slow router never blocks the turn.
                router_degraded = True
                error_code = type(exc).__name__
                used_tool = (
                    "analizar_imagen"
                    if has_image and not payload.user_input.strip()
                    else "buscar_manual"
                )
            finally:
                routing_seconds = time.perf_counter() - routing_start
                router_metrics = self._llm.consume_call_metrics()

            if router_degraded:
                # Report the transport root cause (timeout, unavailable,
                # circuit open, ...) instead of only the exception class.
                error_code = self._router_root_cause(router_metrics, error_code)
                logger.warning(
                    "ROUTER_FALLBACK | turn_id=%s | tool=%s | reason=%s",
                    turn_id,
                    used_tool,
                    error_code,
                )

            if visual_intent and used_tool != "analizar_imagen":
                logger.info(
                    "VISUAL_INTENT | turn_id=%s | confidence=%.2f | signals=%s | "
                    "router_tool=%s | forced_tool=analizar_imagen",
                    turn_id,
                    intent_decision.confidence,
                    ",".join(intent_decision.signals) or intent_decision.reason,
                    used_tool,
                )
                used_tool = "analizar_imagen"

            logger.info(
                "AGENT_ROUTE | turn_id=%s | tool=%s | fallback=%s",
                turn_id,
                used_tool,
                router_degraded,
            )

            contexto_sintesis: list[str] = []

            if used_tool == "buscar_manual":
                current_phase = "embedding"
                embedding_start = time.perf_counter()
                query_vector = self._embedding.embed_text(payload.user_input)
                embedding_seconds = time.perf_counter() - embedding_start

                current_phase = "retrieval"
                logger.info(
                    "MANUAL_SEARCH | turn_id=%s | query_chars=%d",
                    turn_id,
                    len(payload.user_input),
                )
                retrieval_start = time.perf_counter()
                candidates: list[ManualChunk] = self._repo.search(
                    query_vector=query_vector,
                    limit=self._settings.vision_evidence_candidate_limit,
                    min_score=0.20,
                )
                retrieval_seconds = time.perf_counter() - retrieval_start
                chunks = candidates[:VISUAL_INTENT_PAGE_CHUNKS]

                if not chunks:
                    logger.warning(
                        "MANUAL_SEARCH | turn_id=%s | action=no_results | query_chars=%d",
                        turn_id,
                        len(payload.user_input),
                    )
                else:
                    logger.info("MANUAL_SEARCH | turn_id=%s | fragments=%d", turn_id, len(chunks))
                    citation_chunks = list(chunks)
                    if visual_intent:
                        current_phase = "evidence"
                        evidence_start = time.perf_counter()
                        visual_evidence = self._collect_visual_evidence(
                            query_vector, candidates, payload.user_input
                        )
                        evidence_seconds = time.perf_counter() - evidence_start
                    elif self._needs_visual_evidence(chunks):
                        # Degraded/low-density analytic visuals are not fully
                        # represented by their text chunk: keep synthesis text
                        # only, but surface the original figure as traceable
                        # evidence for the UI/VLM evidence path.
                        current_phase = "evidence"
                        evidence_start = time.perf_counter()
                        visual_evidence = self._collect_visual_evidence(
                            query_vector, candidates, payload.user_input
                        )
                        evidence_seconds = time.perf_counter() - evidence_start
                        logger.info(
                            "VISUAL_EVIDENCE | turn_id=%s | reason=visual_chunk_needs_evidence | "
                            "selected=%d",
                            turn_id,
                            len(visual_evidence),
                        )
                    else:
                        # Text-only policy: a conceptual search must not attach
                        # figures even when their similarity crosses a global
                        # threshold.
                        logger.info(
                            "VISUAL_EVIDENCE | turn_id=%s | selected=0 | reason=text_only_policy",
                            turn_id,
                        )

                current_phase = "prompt"
                prompt_start = time.perf_counter()
                contexto_sintesis, context_chars, truncated_chunks = self._build_prompt_context(
                    chunks, turn_id
                )
                prompt_seconds = time.perf_counter() - prompt_start

            elif used_tool == "analizar_imagen":
                vision_analysis: str | None = None
                if payload.image_path:
                    current_phase = "vision"
                    vision_start = time.perf_counter()
                    try:
                        vision_analysis = self._llm.analyze_image(
                            payload.image_path, question=payload.user_input
                        )
                    except UnsupportedVisionModelError:
                        vision_degraded = True
                        error_code = "vision_unsupported"
                        logger.warning(
                            "VISION_FALLBACK | turn_id=%s | phase=vision | "
                            "reason=vision_unsupported",
                            turn_id,
                        )
                    finally:
                        vision_analysis_seconds = time.perf_counter() - vision_start
                        vision_metrics = self._llm.consume_call_metrics()
                        if vision_metrics is not None:
                            vision_analysis_seconds = max(
                                0.0,
                                vision_analysis_seconds - vision_metrics.queue_wait_seconds,
                            )

                    if vision_analysis is not None:
                        contexto_sintesis = [f"[FUENTE: imagen]\n{vision_analysis}"]
                    elif payload.user_input.strip():
                        # The uploaded image cannot be inspected by the local
                        # engine; answer the textual query with the manuals so
                        # the turn still delivers traceable value.
                        used_tool = "buscar_manual"
                        current_phase = "embedding"
                        embedding_start = time.perf_counter()
                        query_vector = self._embedding.embed_text(payload.user_input)
                        embedding_seconds = time.perf_counter() - embedding_start

                        current_phase = "retrieval"
                        retrieval_start = time.perf_counter()
                        candidates = self._repo.search(
                            query_vector=query_vector,
                            limit=self._settings.vision_evidence_candidate_limit,
                            min_score=0.20,
                        )
                        retrieval_seconds = time.perf_counter() - retrieval_start
                        fallback_chunks = candidates[:VISUAL_INTENT_PAGE_CHUNKS]
                        citation_chunks = list(fallback_chunks)
                        current_phase = "prompt"
                        prompt_start = time.perf_counter()
                        contexto_sintesis, context_chars, truncated_chunks = (
                            self._build_prompt_context(fallback_chunks, turn_id)
                        )
                        prompt_seconds = time.perf_counter() - prompt_start
                else:
                    # No uploaded image: the visual intent is satisfied by the
                    # most semantically relevant indexed figure, if any.
                    current_phase = "embedding"
                    embedding_start = time.perf_counter()
                    query_vector = self._embedding.embed_text(payload.user_input)
                    embedding_seconds = time.perf_counter() - embedding_start

                    current_phase = "retrieval"
                    logger.info(
                        "VISUAL_SEARCH | turn_id=%s | query_chars=%d",
                        turn_id,
                        len(payload.user_input),
                    )
                    retrieval_start = time.perf_counter()
                    candidates = self._repo.search(
                        query_vector=query_vector,
                        limit=self._settings.vision_evidence_candidate_limit,
                        min_score=0.20,
                    )
                    retrieval_seconds = time.perf_counter() - retrieval_start

                    current_phase = "evidence"
                    evidence_start = time.perf_counter()
                    visual_evidence = self._collect_visual_evidence(
                        query_vector, candidates, payload.user_input
                    )
                    evidence_seconds = time.perf_counter() - evidence_start

                    if visual_evidence:
                        target = visual_evidence[0]
                        current_phase = "vision"
                        vision_start = time.perf_counter()
                        try:
                            vision_analysis = self._llm.analyze_image(
                                target.analysis_path,
                                question=payload.user_input,
                            )
                        except UnsupportedVisionModelError:
                            vision_degraded = True
                            error_code = "vision_unsupported"
                            logger.warning(
                                "VISION_FALLBACK | turn_id=%s | phase=vision | "
                                "reason=vision_unsupported",
                                turn_id,
                            )
                        finally:
                            vision_analysis_seconds = time.perf_counter() - vision_start
                            vision_metrics = self._llm.consume_call_metrics()
                            if vision_metrics is not None:
                                vision_analysis_seconds = max(
                                    0.0,
                                    vision_analysis_seconds - vision_metrics.queue_wait_seconds,
                                )

                        current_phase = "prompt"
                        prompt_start = time.perf_counter()
                        visual_context_chunks = candidates[:VISUAL_INTENT_PAGE_CHUNKS]
                        citation_chunks = list(visual_context_chunks)
                        text_context, context_chars, truncated_chunks = self._build_prompt_context(
                            visual_context_chunks,
                            turn_id,
                            include_image_paths=False,
                        )
                        prompt_seconds = time.perf_counter() - prompt_start
                        contexto_sintesis = (
                            [f"[FUENTE: imagen]\n{vision_analysis}", *text_context]
                            if vision_analysis is not None
                            else text_context
                        )
                        logger.info(
                            "VISUAL_ANALYSIS | turn_id=%s | evidence=%d | analyzed=%d | "
                            "degraded=%s",
                            turn_id,
                            len(visual_evidence),
                            1 if vision_analysis is not None else 0,
                            vision_degraded,
                        )
                    else:
                        # Avoid rendering unrelated graphics: degrade to a
                        # strictly text-only manual search instead.
                        logger.info(
                            "VISUAL_INTENT | turn_id=%s | action=fallback_to_text | "
                            "reason=no_relevant_visual",
                            turn_id,
                        )
                        used_tool = "buscar_manual"
                        current_phase = "prompt"
                        prompt_start = time.perf_counter()
                        fallback_chunks = candidates[:VISUAL_INTENT_PAGE_CHUNKS]
                        citation_chunks = list(fallback_chunks)
                        contexto_sintesis, context_chars, truncated_chunks = (
                            self._build_prompt_context(fallback_chunks, turn_id)
                        )
                        prompt_seconds = time.perf_counter() - prompt_start

            elif used_tool == "responder_directo":
                contexto_sintesis = ["No se requieren herramientas externas."]

            current_phase = "inference"
            generation_started_at = time.perf_counter()
            respuesta_final = self._llm.generate_response(
                contexto_sintesis,
                payload.user_input,
                attach_images=(used_tool == "analizar_imagen"),
            )
            generation_wall = time.perf_counter() - generation_started_at
            generation_metrics = self._llm.consume_call_metrics()
            image_prep_seconds, inference_seconds, image_stats = self._split_generation(
                generation_wall, generation_metrics
            )

            respuesta_final, citation_stats = CitationRenderer(citation_chunks).render(
                respuesta_final
            )
            if citation_stats.placeholders or citation_stats.incomplete_tails:
                logger.info(
                    "CITATION_RENDER | turn_id=%s | placeholders=%d | replaced=%d | "
                    "incomplete=%d | incomplete_replaced=%d | incomplete_removed=%d | "
                    "fallback=%s",
                    turn_id,
                    citation_stats.placeholders,
                    citation_stats.replaced,
                    citation_stats.incomplete_tails,
                    citation_stats.incomplete_replaced,
                    citation_stats.incomplete_removed,
                    citation_stats.used_fallback_source,
                )

            total_seconds = time.perf_counter() - start_time
            current_phase = "complete"
            turn_degraded = router_degraded or vision_degraded
            degraded_phase = "router" if router_degraded else "vision" if vision_degraded else None
            timings = PhaseTimings(
                routing_seconds=routing_seconds,
                embedding_seconds=embedding_seconds,
                retrieval_seconds=retrieval_seconds,
                evidence_seconds=evidence_seconds,
                prompt_seconds=prompt_seconds,
                image_prep_seconds=image_prep_seconds,
                vision_analysis_seconds=vision_analysis_seconds,
                inference_seconds=inference_seconds,
                total_seconds=total_seconds,
            )
            trace = TurnTrace(
                turn_id=turn_id,
                tool=used_tool,
                timings=timings,
                images_attached=image_stats.images_attached,
                images_skipped=image_stats.images_skipped,
                image_bytes=image_stats.image_bytes,
                image_pixels=image_stats.image_pixels,
                payload_bytes=image_stats.payload_bytes,
                context_chars=context_chars,
                truncated_chunks=truncated_chunks,
                degraded=turn_degraded,
                degraded_phase=degraded_phase,
                error_code=error_code,
                status="degraded" if turn_degraded else "ok",
            )
            logger.info(trace.format_line())

            coverage = self._coverage_reader.coverage(citation_chunks)
            if coverage.has_partial:
                logger.info(
                    "VISUAL_COVERAGE | turn_id=%s | state=%s | visual=%d | pending=%d",
                    turn_id,
                    coverage.state,
                    coverage.retrieved_visual,
                    coverage.pending_visual,
                )

            return OutboundResponseDTO(
                response_text=respuesta_final,
                is_degraded=turn_degraded,
                used_tool=used_tool,
                error_log=error_code,
                elapsed_seconds=total_seconds,
                timings=timings,
                visual_evidence=visual_evidence,
                turn_id=turn_id,
                visual_coverage=coverage.state,
                pending_visual_chunks=coverage.pending_visual,
            )

        except DomainBaseError as exc:
            code = type(exc).__name__
            # Attribute the wall time already spent in generation so a failed
            # turn still reports where the budget went.
            if generation_started_at is not None and inference_seconds == 0.0:
                inference_seconds = max(0.0, time.perf_counter() - generation_started_at)
            total_seconds = time.perf_counter() - start_time
            timings = PhaseTimings(
                routing_seconds=routing_seconds,
                embedding_seconds=embedding_seconds,
                retrieval_seconds=retrieval_seconds,
                evidence_seconds=evidence_seconds,
                prompt_seconds=prompt_seconds,
                image_prep_seconds=image_prep_seconds,
                vision_analysis_seconds=vision_analysis_seconds,
                inference_seconds=inference_seconds,
                total_seconds=total_seconds,
            )
            logger.error(
                "ORCHESTRATION_ERROR | turn_id=%s | phase=%s | error_code=%s",
                turn_id,
                current_phase,
                code,
            )
            logger.info(
                TurnTrace(
                    turn_id=turn_id,
                    tool=used_tool,
                    timings=timings,
                    context_chars=context_chars,
                    truncated_chunks=truncated_chunks,
                    degraded=True,
                    degraded_phase=current_phase,
                    error_code=code,
                    status="error",
                ).format_line()
            )
            return self._handle_graceful_degradation(
                herramienta=used_tool,
                error_code=code,
                elapsed_seconds=total_seconds,
                timings=timings,
                visual_evidence=visual_evidence,
            )
        except Exception as exc:
            code = type(exc).__name__
            if generation_started_at is not None and inference_seconds == 0.0:
                inference_seconds = max(0.0, time.perf_counter() - generation_started_at)
            total_seconds = time.perf_counter() - start_time
            timings = PhaseTimings(
                routing_seconds=routing_seconds,
                embedding_seconds=embedding_seconds,
                retrieval_seconds=retrieval_seconds,
                evidence_seconds=evidence_seconds,
                prompt_seconds=prompt_seconds,
                image_prep_seconds=image_prep_seconds,
                vision_analysis_seconds=vision_analysis_seconds,
                inference_seconds=inference_seconds,
                total_seconds=total_seconds,
            )
            logger.error(
                "ORCHESTRATION_ERROR | turn_id=%s | phase=%s | error_code=%s",
                turn_id,
                current_phase,
                code,
            )
            logger.info(
                TurnTrace(
                    turn_id=turn_id,
                    tool=used_tool,
                    timings=timings,
                    context_chars=context_chars,
                    truncated_chunks=truncated_chunks,
                    degraded=True,
                    degraded_phase=current_phase,
                    error_code=code,
                    status="error",
                ).format_line()
            )
            return self._handle_graceful_degradation(
                herramienta=used_tool,
                error_code=code,
                elapsed_seconds=total_seconds,
                timings=timings,
                visual_evidence=visual_evidence,
            )

    @staticmethod
    def _split_generation(
        generation_wall: float, metrics: LLMCallMetrics | None
    ) -> tuple[float, float, LLMCallMetrics]:
        if metrics is None:
            return 0.0, generation_wall, LLMCallMetrics(operation="generate")
        image_prep = max(0.0, metrics.image_prep_seconds)
        queue_wait = max(0.0, metrics.queue_wait_seconds)
        inference = max(0.0, generation_wall - image_prep - queue_wait)
        return image_prep, inference, metrics

    @staticmethod
    def _router_root_cause(metrics: LLMCallMetrics | None, fallback: str | None) -> str | None:
        """Translate the adapter transport status into a precise degradation code.

        The code is Zero-Log safe (no query, prompt or model output) and lets
        the trace distinguish a slow router from an unavailable or open circuit.
        """
        if metrics is None:
            return fallback
        mapping = {
            "timeout": "router_timeout",
            "unavailable": "router_unavailable",
            "circuit_open": "router_circuit_open",
            "http_error": "router_http_error",
            "transport_error": "router_transport_error",
            "protocol_error": "router_protocol_error",
        }
        return mapping.get(metrics.status, fallback)

    @staticmethod
    def _has_visual_intent(query: str) -> bool:
        """Return True when the operator explicitly asks for a visual artefact."""
        return detect_visual_intent(query).is_visual

    def _build_prompt_context(
        self,
        chunks: Sequence[ManualChunk],
        turn_id: str,
        *,
        include_image_paths: bool = True,
    ) -> tuple[list[str], int, int]:
        """Clip retrieved fragments and keep their source metadata in the prompt."""
        max_chars = self._settings.llm_context_max_chars_per_chunk
        context: list[str] = []
        context_chars = 0
        truncated = 0

        for i, c in enumerate(chunks):
            src = c.metadata.get("source") or c.metadata.get("filename") or "Desconocido"
            pval = c.metadata.get("page") or c.metadata.get("page_number") or c.page
            header = f"=== FRAGMENTO {i + 1} ===\nFUENTE: {src}\nPAGINA: {pval}\n"
            document_title = c.metadata.get("document_title")
            image_title = c.metadata.get("image_title")
            if document_title:
                header += f"DOCUMENTO: {document_title}\n"
            if image_title:
                header += f"IMAGEN: {image_title}\n"
            annotation = coverage_annotation(c)
            if annotation:
                header += f"{annotation}\n"
            # The LLM consumes the optimized derivative, never the
            # full-resolution original kept for the UI.
            if include_image_paths:
                img_paths = c.metadata.get("vision_paths") or c.metadata.get("image_paths")
                if img_paths:
                    header += f"IMAGE_PATHS: {img_paths}\n"

            body = _clip_context(c.content, max_chars)
            if len(body) < len(c.content.strip()):
                truncated += 1
            context_chars += len(header) + 1 + len(body)
            context.append(header + "\n" + body)

        logger.info(
            "PROMPT_CONTEXT | turn_id=%s | chunks=%d | chars=%d | "
            "max_chars_per_chunk=%d | truncated=%d",
            turn_id,
            len(context),
            context_chars,
            max_chars,
            truncated,
        )
        return context, context_chars, truncated

    @staticmethod
    def _cosine_similarity(left: EmbeddingVector, right: EmbeddingVector) -> float:
        if left.dimension != right.dimension:
            return 0.0
        dot = sum(a * b for a, b in zip(left.values, right.values, strict=True))
        left_norm = math.sqrt(sum(value * value for value in left.values))
        right_norm = math.sqrt(sum(value * value for value in right.values))
        if left_norm == 0.0 or right_norm == 0.0:
            return 0.0
        return dot / (left_norm * right_norm)

    @staticmethod
    def _chunk_embedding_input(chunk: ManualChunk) -> str:
        """Return the canonical dense representation for query-time scoring.

        Newly indexed visual chunks persist their compact ``embedding_text``.
        Chunks indexed before that field existed are rebuilt with the same
        ingestion recipe instead of falling back to the richer ``content``,
        which dilutes the figure identity and depresses its similarity.
        """
        if chunk.embedding_text and chunk.embedding_text.strip():
            return chunk.embedding_text
        if not chunk.is_visual:
            return chunk.content
        metadata = chunk.metadata
        theme_summary = str(metadata.get("theme_summary") or "")
        surrounding = str(metadata.get("surrounding_text_context") or "")
        if not theme_summary and not surrounding:
            # Legacy chunk without the enriched visual context: its rich
            # ``content`` is the only faithful representation available.
            return chunk.content
        return build_visual_embedding_text(
            document_title=str(metadata.get("document_title") or ""),
            document_name=str(metadata.get("document_name") or ""),
            image_title=str(metadata.get("image_title") or ""),
            page_number=chunk.page,
            theme_summary=theme_summary,
            surrounding_text_context=surrounding,
        )

    @staticmethod
    def _needs_visual_evidence(chunks: Sequence[ManualChunk]) -> bool:
        """Detect retrieved analytic visuals whose text chunk is insufficient.

        Decorative visuals and chunks without an image path never trigger the
        evidence path. This is intentionally conservative: plain conceptual
        searches keep the existing text-only policy.
        """
        for chunk in chunks:
            if not chunk.is_visual:
                continue
            kind = str(chunk.metadata.get("visual_kind", "")).strip().lower()
            treatment = str(chunk.metadata.get("visual_treatment", "")).strip().lower()
            if kind == "decorative" or treatment == "skip_decorative":
                continue
            if not chunk.metadata.get("image_path") and not chunk.metadata.get("image_paths"):
                continue
            if not bool(chunk.metadata.get("visual_degraded", False)):
                continue
            kind = str(chunk.metadata.get("visual_kind", "")).strip().lower()
            if kind not in {"table", "formula", "chart", "figure", "unknown"}:
                continue
            return True
        return False

    def _collect_visual_evidence(
        self,
        query_vector: EmbeddingVector,
        chunks: Sequence[ManualChunk],
        user_input: str,
    ) -> tuple[VisualEvidenceDTO, ...]:
        """Return semantically relevant visual assets after template filtering.

        Dedicated visual chunks are authoritative because they describe one
        specific figure. Page-level text chunks are used as a fallback only
        when the retrieved pool contains no visual chunk at all: mixing both
        sources would leak every figure drawn on a page regardless of topic.
        Recurrence over distinct document pages discards only corroborated
        template assets, and the final gallery is deduplicated by analysis
        identity and capped to the multimodal budget.
        """
        assets_dir = self._settings.extracted_images_dir.resolve()
        limit = self._settings.vision_max_images_per_turn
        min_similarity = self._settings.vision_evidence_min_similarity

        visual_chunks = [
            c
            for c in chunks
            if c.is_visual
            and self._chunk_image_paths(c)
            and str(c.metadata.get("visual_kind", "")).lower() != "decorative"
        ]
        text_chunks = (
            []
            if visual_chunks
            else [
                chunk for chunk in chunks if not chunk.is_visual and self._chunk_image_paths(chunk)
            ]
        )
        scored_chunks = [*visual_chunks, *text_chunks]

        if not scored_chunks:
            logger.info(
                "VISUAL_EVIDENCE | candidates=0 | selected=0 | top_score=0.000 | "
                "min_similarity=%.2f",
                min_similarity,
            )
            return ()

        vectors = self._embedding.embed_batch(
            [self._chunk_embedding_input(chunk) for chunk in scored_chunks]
        )
        candidates: list[tuple[float, ManualChunk, Path, Path | None, Path | None]] = []
        best_score = 0.0

        for chunk, vector in zip(scored_chunks, vectors, strict=True):
            score = self._cosine_similarity(query_vector, vector)
            best_score = max(best_score, score)
            if score < min_similarity:
                continue

            originals = self._chunk_image_paths(chunk)
            thumbnails = self._chunk_thumb_paths(chunk)
            vision_paths = self._chunk_vision_paths(chunk)
            for index, raw_path in enumerate(originals):
                resolved = self._resolve_asset_path(raw_path, assets_dir)
                if resolved is None:
                    logger.warning(
                        "VISUAL_EVIDENCE | chunk_id=%s | action=skipped | reason=unresolved_path",
                        chunk.chunk_id,
                    )
                    continue

                thumbnail_raw = thumbnails[index] if index < len(thumbnails) else ""
                thumbnail = (
                    self._resolve_asset_path(thumbnail_raw, assets_dir) if thumbnail_raw else None
                )
                vision_raw = vision_paths[index] if index < len(vision_paths) else ""
                vision = self._resolve_asset_path(vision_raw, assets_dir) if vision_raw else None
                candidates.append((score, chunk, resolved, thumbnail, vision))

        candidates.sort(key=lambda candidate: candidate[0], reverse=True)
        occurrences = [
            self._visual_occurrence(score, chunk, resolved, thumbnail, vision)
            for score, chunk, resolved, thumbnail, vision in candidates
        ]
        plan = plan_visual_gallery(
            occurrences,
            TemplateFilterConfig(
                page_ratio=self._settings.vision_template_page_ratio,
                min_distinct_pages=self._settings.vision_template_min_distinct_pages,
                small_scale_px=self._settings.vision_template_small_scale_px,
                enabled=self._settings.vision_template_filter_enabled,
            ),
            intent_exception=query_targets_identity(user_input),
            current_tenant=self._settings.tenant_id,
        )
        evidence = [
            VisualEvidenceDTO(
                image_path=occurrence.image_path,
                image_title=occurrence.image_title,
                document_title=occurrence.document_title,
                page=occurrence.page,
                thumbnail_path=occurrence.thumbnail_path,
                original_path=occurrence.image_path,
                vision_path=occurrence.vision_path,
            )
            for occurrence in plan.kept[:limit]
        ]

        logger.info(
            "VISUAL_EVIDENCE | candidates=%d | selected=%d | top_score=%.3f | "
            "min_similarity=%.2f | groups=%d | template_groups=%d | discarded_template=%d "
            "| discarded_decorative=%d | discarded_deduplicated=%d | discarded_tenant=%d "
            "| pages_unknown=%d | intent_exception=%s",
            len(scored_chunks),
            len(evidence),
            best_score,
            min_similarity,
            plan.groups,
            plan.template_groups,
            plan.discarded_template_ratio,
            plan.discarded_decorative,
            plan.discarded_deduplicated,
            plan.discarded_tenant,
            plan.pages_unknown,
            plan.intent_exception,
        )
        return tuple(evidence)

    def _visual_occurrence(
        self,
        score: float,
        chunk: ManualChunk,
        resolved: Path,
        thumbnail: Path | None,
        vision: Path | None,
    ) -> VisualAssetOccurrence:
        """Build one Zero-Log occurrence from a resolved asset and its chunk."""
        return VisualAssetOccurrence(
            tenant_id=str(chunk.metadata.get("tenant_id") or self._settings.tenant_id),
            document_key=str(
                chunk.metadata.get("document_id")
                or chunk.metadata.get("source")
                or chunk.metadata.get("filename")
                or "unknown"
            ),
            asset_digest=str(
                chunk.metadata.get("vision_sha256") or chunk.metadata.get("image_sha256") or ""
            ),
            image_path=str(resolved),
            thumbnail_path=str(thumbnail or resolved),
            vision_path=str(vision) if vision is not None else None,
            page=max(1, int(chunk.page)),
            document_pages=self._metadata_int(chunk, "document_page_count"),
            visual_kind=str(chunk.metadata.get("visual_kind") or ""),
            visual_treatment=str(chunk.metadata.get("visual_treatment") or ""),
            width=self._metadata_int(chunk, "vision_width", "original_width"),
            height=self._metadata_int(chunk, "vision_height", "original_height"),
            page_height=self._metadata_float(chunk, "page_height"),
            image_top=self._metadata_float(chunk, "image_top"),
            image_bottom=self._metadata_float(chunk, "image_bottom"),
            score=score,
            image_title=str(chunk.metadata.get("image_title") or ""),
            document_title=str(
                chunk.metadata.get("document_title") or chunk.metadata.get("source") or ""
            ),
        )

    @staticmethod
    def _metadata_int(chunk: ManualChunk, *keys: str) -> int:
        for key in keys:
            raw = chunk.metadata.get(key)
            if raw is None or isinstance(raw, bool):
                continue
            try:
                return int(float(raw))
            except (TypeError, ValueError):
                continue
        return 0

    @staticmethod
    def _metadata_float(chunk: ManualChunk, *keys: str) -> float:
        for key in keys:
            raw = chunk.metadata.get(key)
            if raw is None or isinstance(raw, bool):
                continue
            try:
                return float(raw)
            except (TypeError, ValueError):
                continue
        return 0.0

    @staticmethod
    def _chunk_image_paths(chunk: ManualChunk) -> list[str]:
        single = chunk.metadata.get("image_path")
        if isinstance(single, str) and single.strip():
            return [single.strip()]
        multiple = chunk.metadata.get("image_paths")
        if isinstance(multiple, str):
            return [path.strip() for path in multiple.split("|") if path.strip()]
        return []

    @staticmethod
    def _chunk_thumb_paths(chunk: ManualChunk) -> list[str]:
        single = chunk.metadata.get("thumb_path")
        if isinstance(single, str) and single.strip():
            return [single.strip()]
        multiple = chunk.metadata.get("thumb_paths")
        if isinstance(multiple, str):
            return [path.strip() for path in multiple.split("|") if path.strip()]
        return []

    @staticmethod
    def _chunk_vision_paths(chunk: ManualChunk) -> list[str]:
        single = chunk.metadata.get("vision_path")
        if isinstance(single, str) and single.strip():
            return [single.strip()]
        multiple = chunk.metadata.get("vision_paths")
        if isinstance(multiple, str):
            return [path.strip() for path in multiple.split("|") if path.strip()]
        return []

    @staticmethod
    def _resolve_asset_path(raw_path: str, assets_dir: Path) -> Path | None:
        candidate = Path(raw_path)
        for path in (candidate, assets_dir / candidate.name):
            if path.suffix.lower() not in ALLOWED_VISUAL_ASSET_SUFFIXES:
                continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved.is_file() and resolved.is_relative_to(assets_dir):
                return resolved
        return None

    def _handle_graceful_degradation(
        self,
        *,
        herramienta: str,
        error_code: str,
        elapsed_seconds: float,
        timings: PhaseTimings,
        visual_evidence: tuple[VisualEvidenceDTO, ...],
    ) -> OutboundResponseDTO:
        return OutboundResponseDTO(
            response_text=(
                f"Aviso del sistema: no se pudo completar el turno (codigo: {error_code})."
            ),
            is_degraded=True,
            used_tool=herramienta,
            error_log=error_code,
            elapsed_seconds=elapsed_seconds,
            timings=timings,
            visual_evidence=visual_evidence,
        )
