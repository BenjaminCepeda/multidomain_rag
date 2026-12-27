# Spec anchor: [[spec-multimodal-flows]] §8.5/§8.6 · [[spec-technical-debt]]
# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] · [[spec-phase4-c-visual-role-lifecycle]]
# Contract: [[spec-contracts-schemas]] §10.7
# src/application/use_cases/orchestrate_agent.py
import logging
import math
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

from src.application.dtos.agent_dtos import (
    InboundPayloadDTO,
    OutboundResponseDTO,
    VisualEvidenceDTO,
)
from src.domain.exceptions.core_errors import DomainBaseError, UnsupportedVisionModelError
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.router_diagnostics import (
    CONTRAST_NONE,
    ROUTER_DEGRADATION_CODES,
    RouterTurnEvidence,
)
from src.domain.models.service_status import LLMServiceStatus
from src.domain.models.telemetry import LLMCallMetrics, PhaseTimings, TurnTrace
from src.domain.models.visual import ALLOWED_VISUAL_ASSET_SUFFIXES
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.llm_engine import ILLMEngine
from src.domain.ports.router_diagnostics import IRouterEvidenceRecorder, IRouterTelemetryProvider
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.vision_readiness import IVisionReadinessProvider
from src.domain.ports.visual_enrichment_ledger import IVisualCoverageReader
from src.domain.services.citation_renderer import CitationRenderer
from src.domain.services.query_intent import (
    EXEMPT_AVAILABILITY,
    EXEMPT_CAPABILITIES,
    EXEMPT_NONE,
    classify_exempt_intent,
)
from src.domain.services.vision_readiness import (
    VISION_MEMORY_BUDGET_EXCEEDED,
    VISION_OUTCOME_DEFER,
    VisionReadinessDecision,
    evaluate_vision_readiness,
)
from src.domain.services.visual_coverage import (
    MetadataVisualCoverageReader,
    coverage_annotation,
)
from src.domain.services.visual_embedding import build_visual_embedding_text
from src.domain.services.visual_intent import detect_visual_intent
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

ALLOWED_TOOLS = frozenset({"buscar_manual", "analizar_imagen", "responder_directo"})

VISUAL_INTENT_PAGE_CHUNKS = 3

ABSENCE_MESSAGE = "No hay informacion relevante en los documentos para responder."
ROUTER_UNAVAILABLE_MESSAGE = (
    "Aviso del sistema: el enrutador de consultas no esta disponible; "
    "no se pudo evaluar la evidencia documental. Intente de nuevo."
)
VISION_REJECT_MESSAGE = (
    "Aviso del sistema: el rol visual no esta disponible; no se adjuntaron images "
    "ni se realizo inferencia de prueba (codigo: vision_role_unavailable)."
)
VISION_BUDGET_EXCEEDED_MESSAGE = (
    "Aviso del sistema: presupuesto de memoria insuficiente para activar vision; "
    "degradacion trazable sin carga del modelo (codigo: vision_memory_budget_exceeded)."
)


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
        readiness_provider: IVisionReadinessProvider | None = None,
        router_telemetry_provider: IRouterTelemetryProvider | None = None,
        router_evidence_recorder: IRouterEvidenceRecorder | None = None,
        contrast_mode: str = CONTRAST_NONE,
        contrast_configuration_code: str = "none",
    ) -> None:
        self._llm: ILLMEngine = llm_engine
        self._repo: IVectorRepository = vector_repo
        self._embedding: IEmbeddingService = embedding
        self._settings = settings
        self._coverage_reader: IVisualCoverageReader = (
            coverage_reader or MetadataVisualCoverageReader()
        )
        self._readiness_provider = readiness_provider
        self._router_telemetry_provider = router_telemetry_provider
        self._router_evidence_recorder = router_evidence_recorder
        self._contrast_mode = contrast_mode
        self._contrast_configuration_code = contrast_configuration_code
        self._local = threading.local()

    def execute(self, payload: InboundPayloadDTO) -> OutboundResponseDTO:
        """Run one turn and assemble/record its objective router evidence."""
        collector: dict[str, object] = {
            "router_called": False,
            "router_metrics": None,
            "decision_produced": False,
        }
        previous = getattr(self._local, "router_evidence", None)
        self._local.router_evidence = collector
        result: OutboundResponseDTO | None = None
        evidence: RouterTurnEvidence | None = None
        try:
            result = self._execute_impl(payload)
        finally:
            self._local.router_evidence = previous
            provider = self._router_telemetry_provider
            if result is not None and bool(collector["router_called"]) and provider is not None:
                evidence = self._assemble_router_evidence(result, collector, provider)
                logger.info(evidence.format_line())
                if self._router_evidence_recorder is not None:
                    self._router_evidence_recorder.record(evidence)
        assert result is not None
        return replace(result, router_evidence=evidence) if evidence is not None else result

    def _assemble_router_evidence(
        self,
        result: OutboundResponseDTO,
        collector: dict[str, object],
        provider: IRouterTelemetryProvider,
    ) -> RouterTurnEvidence:
        """Merge passive adapter telemetry with the turn's closed degradation code."""
        snapshot = provider.router_telemetry_snapshot()
        latency = snapshot.latency
        metrics = cast("LLMCallMetrics | None", collector.get("router_metrics"))
        if metrics is not None:
            latency = replace(
                latency,
                connect_seconds=metrics.connect_seconds or latency.connect_seconds,
                ttfb_seconds=metrics.ttfb_seconds or latency.ttfb_seconds,
                transport_seconds=metrics.transport_seconds or latency.transport_seconds,
                queue_wait_seconds=metrics.queue_wait_seconds or latency.queue_wait_seconds,
                role_activation_seconds=(
                    metrics.role_activation_seconds or latency.role_activation_seconds
                ),
                total_seconds=max(metrics.total_seconds, latency.total_seconds),
                payload_bytes=metrics.payload_bytes or latency.payload_bytes,
            )
        degradation_code = (
            result.degradation_code if result.degradation_code in ROUTER_DEGRADATION_CODES else None
        )
        return RouterTurnEvidence(
            turn_id=result.turn_id or uuid.uuid4().hex,
            tenant_id=str(getattr(self._settings, "tenant_id", "default")),
            latency=latency,
            degradation_code=degradation_code,
            breaker=snapshot.breaker,
            residency=snapshot.residency,
            sequential=snapshot.sequential,
            single_tenant=snapshot.single_tenant,
            effective_concurrency=snapshot.effective_concurrency,
            contrast_mode=self._contrast_mode,
            contrast_configuration_code=self._contrast_configuration_code,
            decision_produced=bool(collector["decision_produced"]),
        )

    def _execute_impl(self, payload: InboundPayloadDTO) -> OutboundResponseDTO:
        turn_id = uuid.uuid4().hex
        has_image: bool = payload.image_path is not None
        intent_decision = detect_visual_intent(payload.user_input)
        visual_intent = intent_decision.is_visual
        exempt = classify_exempt_intent(
            payload.user_input, has_image=has_image, visual_intent=visual_intent
        )
        exempt_category = exempt.category
        start_time = time.perf_counter()
        if exempt_category != EXEMPT_NONE:
            return self._respond_exempt(exempt_category, turn_id, start_time)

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
        evidence_state = "unknown_degraded"
        degradation_code: str | None = None
        effective_degraded_phase = "none"
        vision_outcome = "none"
        precheck_seconds = 0.0
        vision_decision = None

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
                collector = getattr(self._local, "router_evidence", None)
                if collector is not None:
                    collector["router_called"] = True
                    collector["router_metrics"] = router_metrics
                    collector["decision_produced"] = not router_degraded

            if router_degraded:
                # Report the transport root cause (timeout, unavailable,
                # circuit open, ...) instead of only the exception class.
                error_code = self._router_root_cause(router_metrics, error_code)
                degradation_code = error_code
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
                        visual_evidence = self._collect_visual_evidence(query_vector, candidates)
                        evidence_seconds = time.perf_counter() - evidence_start
                    elif self._needs_visual_evidence(chunks):
                        # Degraded/low-density analytic visuals are not fully
                        # represented by their text chunk: keep synthesis text
                        # only, but surface the original figure as traceable
                        # evidence for the UI/VLM evidence path.
                        current_phase = "evidence"
                        evidence_start = time.perf_counter()
                        visual_evidence = self._collect_visual_evidence(query_vector, candidates)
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
                    visual_evidence = self._collect_visual_evidence(query_vector, candidates)
                    evidence_seconds = time.perf_counter() - evidence_start

                    if visual_evidence:
                        target = visual_evidence[0]
                        textual_basis = any(not c.is_visual for c in candidates)
                        readiness_decision = self._readiness_decision(textual_basis)
                        vision_decision = readiness_decision
                        if readiness_decision is not None:
                            precheck_seconds = readiness_decision.precheck_seconds
                            logger.info(
                                "VISION_PRECHECK | turn_id=%s | action=%s | code=%s "
                                "| precheck_ms=%.1f",
                                turn_id,
                                readiness_decision.outcome,
                                readiness_decision.code,
                                precheck_seconds * 1000.0,
                            )
                            if not readiness_decision.ready:
                                vision_outcome = readiness_decision.outcome
                                if vision_outcome != VISION_OUTCOME_DEFER:
                                    return self._vision_blocked(
                                        turn_id=turn_id,
                                        used_tool=used_tool,
                                        decision=readiness_decision,
                                        start_time=start_time,
                                        context_chars=context_chars,
                                        truncated_chunks=truncated_chunks,
                                        exempt_category=exempt_category,
                                        visual_evidence=visual_evidence,
                                        citation_chunks=citation_chunks,
                                        precheck_seconds=precheck_seconds,
                                        routing_seconds=routing_seconds,
                                        embedding_seconds=embedding_seconds,
                                        retrieval_seconds=retrieval_seconds,
                                        evidence_seconds=evidence_seconds,
                                        prompt_seconds=prompt_seconds,
                                    )
                                vision_degraded = True
                                error_code = readiness_decision.code
                                degradation_code = readiness_decision.code
                                effective_degraded_phase = "vision"
                                logger.warning(
                                    "VISION_FALLBACK | turn_id=%s | phase=vision | reason=%s",
                                    turn_id,
                                    readiness_decision.code,
                                )
                        if vision_outcome != VISION_OUTCOME_DEFER:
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

            has_context = bool(contexto_sintesis)
            if router_degraded:
                effective_degraded_phase = "router"
                evidence_state = "present" if has_context else "unknown_degraded"
                degradation_code = error_code
            elif vision_degraded:
                effective_degraded_phase = "vision"
                evidence_state = "present" if has_context else "unknown_degraded"
                degradation_code = error_code or "vision_unsupported"
            else:
                effective_degraded_phase = "none"
                evidence_state = "present" if has_context else "absent"
                degradation_code = None if has_context else "evidence_absent"

            total_seconds = time.perf_counter() - start_time
            current_phase = "complete"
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
            if router_degraded and not has_context:
                logger.info(
                    TurnTrace(
                        turn_id=turn_id,
                        tool=used_tool,
                        timings=timings,
                        context_chars=context_chars,
                        truncated_chunks=truncated_chunks,
                        degraded=True,
                        degraded_phase="router",
                        error_code=error_code,
                        status="degraded",
                        evidence_state="unknown_degraded",
                        degradation_code=error_code,
                        exempt_category=exempt_category,
                    ).format_line()
                )
                coverage = self._coverage_reader.coverage(citation_chunks)
                return OutboundResponseDTO(
                    response_text=ROUTER_UNAVAILABLE_MESSAGE,
                    is_degraded=True,
                    used_tool=used_tool,
                    error_log=error_code,
                    elapsed_seconds=total_seconds,
                    timings=timings,
                    visual_evidence=visual_evidence,
                    turn_id=turn_id,
                    visual_coverage=coverage.state,
                    pending_visual_chunks=coverage.pending_visual,
                    evidence_state="unknown_degraded",
                    degradation_code=error_code,
                    degraded_phase="router",
                    exempt_category=exempt_category,
                )

            attach_images = used_tool == "analizar_imagen"
            if attach_images and vision_decision is None and self._readiness_provider is not None:
                readiness_decision = self._readiness_decision(has_context)
                vision_decision = readiness_decision
                if readiness_decision is not None:
                    precheck_seconds = readiness_decision.precheck_seconds
                    timings = replace(timings, precheck_seconds=precheck_seconds)
                    logger.info(
                        "VISION_PRECHECK | turn_id=%s | action=%s | code=%s | precheck_ms=%.1f",
                        turn_id,
                        readiness_decision.outcome,
                        readiness_decision.code,
                        precheck_seconds * 1000.0,
                    )
            elif vision_decision is not None:
                readiness_decision = vision_decision
            else:
                readiness_decision = None
            if readiness_decision is not None and not readiness_decision.ready:
                attach_images = False
                contexto_sintesis = [
                    "\n".join(line for line in item.splitlines() if "IMAGE_PATHS:" not in line)
                    for item in contexto_sintesis
                ]
                degradation_code = readiness_decision.code
                effective_degraded_phase = "vision"
                error_code = readiness_decision.code

            current_phase = "inference"
            image_stats = self._empty_image_stats()
            if not has_context:
                respuesta_final = ABSENCE_MESSAGE
            else:
                generation_started_at = time.perf_counter()
                respuesta_final = self._llm.generate_response(
                    contexto_sintesis,
                    payload.user_input,
                    attach_images=attach_images,
                )
                generation_wall = time.perf_counter() - generation_started_at
                generation_metrics = self._llm.consume_call_metrics()
                image_prep_seconds, inference_seconds, image_stats = self._split_generation(
                    generation_wall, generation_metrics
                )
                if generation_metrics is not None:
                    timings = replace(
                        timings,
                        precheck_seconds=max(timings.precheck_seconds, precheck_seconds)
                        + max(0.0, generation_metrics.precheck_seconds),
                        fallback_seconds=max(0.0, generation_metrics.fallback_seconds),
                    )
                elif precheck_seconds > 0.0:
                    timings = replace(timings, precheck_seconds=precheck_seconds)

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
            turn_degraded = router_degraded or vision_degraded or vision_outcome != "none"
            degraded_phase = effective_degraded_phase if turn_degraded else None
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
                evidence_state=evidence_state,
                degradation_code=degradation_code,
                exempt_category=exempt_category,
                vision_outcome=vision_outcome,
                precheck_seconds=precheck_seconds,
                fallback_seconds=timings.fallback_seconds,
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
                evidence_state=evidence_state,
                degradation_code=degradation_code,
                degraded_phase=effective_degraded_phase,
                exempt_category=exempt_category,
                vision_outcome=vision_outcome,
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
            phase, degradation_code = self._failure_attribution(current_phase, code)
            logger.info(
                TurnTrace(
                    turn_id=turn_id,
                    tool=used_tool,
                    timings=timings,
                    context_chars=context_chars,
                    truncated_chunks=truncated_chunks,
                    degraded=True,
                    degraded_phase=phase,
                    error_code=code,
                    status="error",
                    evidence_state="unknown_degraded",
                    degradation_code=degradation_code,
                    exempt_category=exempt_category,
                ).format_line()
            )
            return self._handle_graceful_degradation(
                herramienta=used_tool,
                error_code=code,
                elapsed_seconds=total_seconds,
                timings=timings,
                visual_evidence=visual_evidence,
                degraded_phase=phase,
                degradation_code=degradation_code,
                exempt_category=exempt_category,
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
            phase, degradation_code = self._failure_attribution(current_phase, code)
            logger.info(
                TurnTrace(
                    turn_id=turn_id,
                    tool=used_tool,
                    timings=timings,
                    context_chars=context_chars,
                    truncated_chunks=truncated_chunks,
                    degraded=True,
                    degraded_phase=phase,
                    error_code=code,
                    status="error",
                    evidence_state="unknown_degraded",
                    degradation_code=degradation_code,
                    exempt_category=exempt_category,
                ).format_line()
            )
            return self._handle_graceful_degradation(
                herramienta=used_tool,
                error_code=code,
                elapsed_seconds=total_seconds,
                timings=timings,
                visual_evidence=visual_evidence,
                degraded_phase=phase,
                degradation_code=degradation_code,
                exempt_category=exempt_category,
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
    ) -> tuple[VisualEvidenceDTO, ...]:
        """Return only visual assets that are semantically relevant to the query.

        Dedicated visual chunks are authoritative because they describe one
        specific figure. Page-level text chunks are used as a fallback only
        when the retrieved pool contains no visual chunk at all: mixing both
        sources would leak every figure drawn on a page regardless of topic.
        Assets are deduplicated and capped to the multimodal budget.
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
        top_score = best_score

        evidence: list[VisualEvidenceDTO] = []
        seen_paths: set[str] = set()
        seen_hashes: set[str] = set()
        for _score, chunk, resolved, thumbnail, vision in candidates:
            resolved_key = str(resolved)
            digest = chunk.metadata.get("image_sha256")
            digest_key = str(digest) if digest else ""
            if resolved_key in seen_paths or (digest_key and digest_key in seen_hashes):
                continue
            seen_paths.add(resolved_key)
            if digest_key:
                seen_hashes.add(digest_key)

            evidence.append(
                VisualEvidenceDTO(
                    image_path=str(resolved),
                    image_title=str(chunk.metadata.get("image_title") or ""),
                    document_title=str(
                        chunk.metadata.get("document_title") or chunk.metadata.get("source") or ""
                    ),
                    page=chunk.page,
                    thumbnail_path=str(thumbnail or resolved),
                    original_path=str(resolved),
                    vision_path=str(vision) if vision is not None else None,
                )
            )
            if len(evidence) >= limit:
                break

        logger.info(
            "VISUAL_EVIDENCE | candidates=%d | selected=%d | top_score=%.3f | min_similarity=%.2f",
            len(scored_chunks),
            len(evidence),
            top_score,
            min_similarity,
        )
        return tuple(evidence)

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
        degraded_phase: str = "none",
        degradation_code: str | None = None,
        exempt_category: str = "none",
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
            evidence_state="unknown_degraded",
            degradation_code=degradation_code or error_code,
            degraded_phase=degraded_phase,
            exempt_category=exempt_category,
        )

    def _readiness_decision(self, has_textual_basis: bool) -> VisionReadinessDecision | None:
        """Perform at most one passive readiness probe per turn."""
        if self._readiness_provider is None:
            return None
        return evaluate_vision_readiness(
            self._readiness_provider.check_vision_readiness(),
            has_textual_basis=has_textual_basis,
            lane="query",
        )

    def _vision_blocked(
        self,
        *,
        turn_id: str,
        used_tool: str,
        decision: VisionReadinessDecision,
        start_time: float,
        context_chars: int,
        truncated_chunks: int,
        exempt_category: str,
        visual_evidence: tuple[VisualEvidenceDTO, ...],
        citation_chunks: list[ManualChunk],
        precheck_seconds: float,
        routing_seconds: float,
        embedding_seconds: float,
        retrieval_seconds: float,
        evidence_seconds: float,
        prompt_seconds: float,
    ) -> OutboundResponseDTO:
        """Controlled reject or traceable degradation without vision inference."""
        timings = PhaseTimings(
            routing_seconds=routing_seconds,
            embedding_seconds=embedding_seconds,
            retrieval_seconds=retrieval_seconds,
            evidence_seconds=evidence_seconds,
            prompt_seconds=prompt_seconds,
            precheck_seconds=precheck_seconds,
            total_seconds=time.perf_counter() - start_time,
        )
        message = (
            VISION_BUDGET_EXCEEDED_MESSAGE
            if decision.code == VISION_MEMORY_BUDGET_EXCEEDED
            else VISION_REJECT_MESSAGE
        )
        logger.info(
            TurnTrace(
                turn_id=turn_id,
                tool=used_tool,
                timings=timings,
                context_chars=context_chars,
                truncated_chunks=truncated_chunks,
                degraded=True,
                degraded_phase="vision",
                error_code=decision.code,
                status="degraded",
                evidence_state="unknown_degraded",
                degradation_code=decision.code,
                exempt_category=exempt_category,
                vision_outcome=decision.outcome,
                precheck_seconds=precheck_seconds,
            ).format_line()
        )
        coverage = self._coverage_reader.coverage(citation_chunks)
        return OutboundResponseDTO(
            response_text=message,
            is_degraded=True,
            used_tool=used_tool,
            error_log=decision.code,
            elapsed_seconds=time.perf_counter() - start_time,
            timings=timings,
            visual_evidence=visual_evidence,
            turn_id=turn_id,
            visual_coverage=coverage.state,
            pending_visual_chunks=coverage.pending_visual,
            evidence_state="unknown_degraded",
            degradation_code=decision.code,
            degraded_phase="vision",
            exempt_category=exempt_category,
            vision_outcome=decision.outcome,
        )

    @staticmethod
    def _failure_attribution(phase: str, code: str) -> tuple[str, str]:
        """Map the failing phase into the closed SAD-17 phase/code taxonomy."""
        if phase == "embedding":
            return "embedding", "embedding_error"
        if phase in {"retrieval", "evidence"}:
            return "retrieval", "retrieval_error"
        if phase in {"vision", "router"}:
            return phase, code
        return "none", code

    @staticmethod
    def _empty_image_stats() -> LLMCallMetrics:
        return LLMCallMetrics(operation="generate")

    def _availability_message(self) -> str:
        """Passive role status without inference, role switch or documental lookup."""
        try:
            status = self._llm.check_role_availability()
        except Exception:
            status = LLMServiceStatus.unknown()
        text_state = "disponible" if status.text.available else "no disponible"
        vision_state = "disponible" if status.vision.available else "no disponible"
        return (
            f"Estado del servicio: rol de texto {text_state}; "
            f"rol visual {vision_state}. Verificacion pasiva, sin inferencia de prueba."
        )

    def _respond_exempt(
        self, category: str, turn_id: str, start_time: float
    ) -> OutboundResponseDTO:
        """Answer non-documental intents without router, retrieval or generation."""
        if category == EXEMPT_AVAILABILITY:
            response_text = self._availability_message()
        elif category == EXEMPT_CAPABILITIES:
            response_text = (
                "Capacidades: respondo consultas sobre los manuales indexados, "
                "presento evidencia visual asociada y analizo imagenes adjuntas "
                "o indizadas con el modelo local disponible."
            )
        else:
            response_text = (
                "Estoy listo para ayudar. Puedo consultar los manuales indexados, "
                "mostrar evidencia visual y analizar imagenes."
            )
        total_seconds = time.perf_counter() - start_time
        timings = PhaseTimings(total_seconds=total_seconds)
        logger.info(
            "EXEMPT_INTENT | turn_id=%s | category=%s | tool=responder_directo",
            turn_id,
            category,
        )
        logger.info(
            TurnTrace(
                turn_id=turn_id,
                tool="responder_directo",
                timings=timings,
                evidence_state="not_applicable",
                degradation_code=None,
                exempt_category=category,
                status="ok",
            ).format_line()
        )
        return OutboundResponseDTO(
            response_text=response_text,
            is_degraded=False,
            used_tool="responder_directo",
            elapsed_seconds=total_seconds,
            timings=timings,
            turn_id=turn_id,
            evidence_state="not_applicable",
            degradation_code=None,
            degraded_phase="none",
            exempt_category=category,
        )
