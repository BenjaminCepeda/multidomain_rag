# SAD-01 · Línea base legacy (estado real en ejecución)

Este nodo es la **fuente de verdad del estado actual**. Describe lo que el repositorio hace hoy, sin proponer cambios. El estado deseado vive en [[.ai-wiki/spec-architecture-target]]; las divergencias se registran en [[.ai-wiki/spec-technical-debt]].

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-testing-quality]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-adr-observed]].

## 1. Identidad y propósito

`multidomain_rag` es un motor RAG local y agnóstico al dominio que ingesta manuales técnicos PDF, indexa fragmentos de texto y figuras en Qdrant y responde preguntas con un LLM local, con citas trazables y evidencia visual. Punto de entrada: `main.py` → `CompositionRoot().build()` → `UserInterfaceApplication.build_interface()` → Gradio en `127.0.0.1:7860`.

Stack vigente: Python 3.13.16, `uv` + `uv.lock`, Gradio 5.29.0, Qdrant client 1.12.0, PyMuPDF 1.25.1, sentence-transformers, PyTorch 2.6.0 CPU, `BAAI/bge-m3` (1024 dims), Faster-Whisper + pydub/`audioop-lts`, Pydantic v2 + pydantic-settings, Pillow, `requests`.

## 2. Arquitectura hexagonal observada

```mermaid
flowchart LR
    UI["presentation/<br/>web_app.py · ui_state_presenter.py"] --> UC["application/use_cases<br/>ingest_manual · orchestrate_agent · manage_sources"]
    UI --> DTO["application/dtos<br/>Inbound/Outbound/Ingestion"]
    UC --> DOM["domain/<br/>models · ports · services · exceptions"]
    INF["infrastructure/<br/>adapters · config · composition · hardware"] -.implementa.-> DOM
    INF --> UC
    ROOT["main.py + CompositionRoot"] --> UI
```

| Capa | Contenido real | Dependencias permitidas observadas |
|---|---|---|
| `src/domain/` | `models/` (agent, document, embedding, ids, telemetry), `ports/` (audio_service, document_extractor, embedding_service, llm_engine, vector_repository), `services/` (citation_renderer, file_fingerprint, visual_embedding, visual_intent), `exceptions/core_errors.py` | No importa de otras capas ✅ |
| `src/application/` | `dtos/agent_dtos.py`, `dtos/ingestion_dtos.py`; `use_cases/ingest_manual.py`, `orchestrate_agent.py`, `manage_sources.py` | Dominio + `infrastructure.config.settings` ⚠️ (ver D-07/D-08) |
| `src/infrastructure/` | Adaptadores `embedding_adapter.py`, `local_llm_adapter.py`, `pymupdf_adapter.py`, `qdrant_adapter.py`, `stt_adapter.py`; `config/settings.py`; `composition/root.py`; `hardware/device_factory.py` | Dominio + aplicación + configuración |
| `src/presentation/` | `web_app.py` (Gradio), `ui_state_presenter.py`, `assets/style.css` | Aplicación + composición + DTOs |

**Nota de dependencia:** la regla `presentation → application → domain ← infrastructure` se cumple en la mayoría de los módulos, pero los casos de uso importan `Settings` directamente y `qdrant_adapter` importa el adaptador de embeddings. No hay `import-linter` que lo enforced (D-11).

## 3. Puertos y adaptadores vigentes

| Puerto (`domain/ports`) | Implementación real | Responsabilidad |
|---|---|---|
| `IEmbeddingService` | `SentenceTransformerEmbeddingAdapter` | `embed_text`, `embed_batch`, `embed_chunks` (usa `chunk.embedding_input`), `dimension`, `model_name` |
| `ILLMEngine` | `LocalLLMAdapter` | Enrutador con `json_schema`, generación con compuerta multimodal, `analyze_image`, `health_check`, métricas por hilo |
| `IVectorRepository` | `QdrantAdapter` | Colección híbrida dense+sparse, upsert determinista, búsqueda RRF, dedupe por `file_hash`, gestión de fuentes |
| `IDocumentExtractor` | `PyMuPDFAdapter` | Extracción de párrafos + figuras, derivados visuales y metadatos enriquecidos |
| `IAudioService` | `STTAdapter` | `is_stt_available`, `is_tts_available=False`, `listen`/`speak` lanzan `HardwareDegradationError`; `transcribe(path)` concreto |

Detalle de firmas, VOs, DTOs y esquemas: [[.ai-wiki/spec-contracts-schemas]].

## 4. Capacidades actuales

1. **Ingesta PDF** con deduplicación por SHA-256 de archivo, paralelismo acotado, micro-lotes de 250 y aislamiento por archivo.
2. **Indexación visual**: una imagen por chunk con título, tema, contexto circundante, resumen macro del documento, derivado para visión y miniatura; texto de embedding compacto (≤400 chars) distinto del `content` rico.
3. **Recuperación híbrida**: dense (coseno, `dense`, 1024) + sparse BM25 (`Qdrant/bm25`) fusionados por RRF; ids de punto derivados de SHA-256 enmascarado a 63 bits.
4. **Orquestación multimodal**: enrutador LLM con fail-open y circuit breaker, detector determinista de intención visual que puede forzar `analizar_imagen`, evidencia visual re-puntuada por similitud coseno, y *fallback* a búsqueda textual.
5. **Citaciones**: `CitationRenderer` sustituye marcadores genéricos `[Archivo, Pág N]` por el nombre real de la fuente y repara citas truncadas al final de línea.
6. **Telemetría Zero-Log**: `TurnTrace`, `PhaseTimings` y `LLMCallMetrics` registran tiempos,(bytes, píxeles, degeneración) sin contenido de documento ni consultas.
7. **Gestión de fuentes**: listar, eliminar y purgar, con cascada a archivos físicos y activos extraídos dentro de `data_root`.
8. **Audio**: normalización pydub a 16 kHz mono y transcripción local Faster-Whisper (solo rellena el cuadro de texto; no alimenta directamente el orquestador). TTS no implementado.
9. **UI Gradio**: pestañas Estado / Ingesta / Operación, carga y cámara de imágenes, micrófono oculto controlado por JS, galería de evidencia original bajo demanda y selector de política (`auto`/`normal`/`extended`, actualmente inerte).

## 5. Flujos y presupuestos

Detalle paso a paso en [[.ai-wiki/spec-multimodal-flows]]. Presupuestos vigentes (defaults de `Settings`): 3 imágenes por turno, 1600 px de arista larga, JPEG 80, 1.5 MB/imagen, 4 MB de payload total, miniatura 512 px, 900 chars por fragmento en prompt, 24 candidatos visuales, similitud mínima 0.55, `llm_max_concurrency=1`, `queue_timeout=30s`.

## 6. Calidad y estado de pruebas

147 pruebas unitarias en 14 archivos, todas verdes; cobertura global 69.35% frente a umbral 80% (`--cov-fail-under=80`) → compuerta `pytest` roja. `ruff`, `ruff format` y `mypy --strict` en verde. Inventario detallado en [[.ai-wiki/spec-testing-quality]].

## 7. Divergencias respecto de la SAD objetivo

| SAD objetivo | Realidad de la línea base |
|---|---|
| Políticas `NormalIngestionPolicy` / `ExtendedIngestionPolicy` + checkpointing | No implementadas; la UI expone el selector pero el caso de uso no lo consume (D-05) |
| `SearchManualsUseCase` y `SynthesizeResponseUseCase` extraídos | Un único `OrchestrateAgentUseCase` (D-12) |
| `IChunker` e `IIngestionPolicy` como puertos | No existen; el chunking vive en `PyMuPDFAdapter` (D-12) |
| `IVectorRepository.search` filtra por `min_score` | Parámetro presente pero ignorado (D-02) |
| Idempotencia vía `exists_by_id` | `exists_by_id` devuelve `False`; la dedupe real es por `file_hash` (D-03) |
| Sin `os.getenv` fuera de `Settings` | Dos excepciones en `device_factory.py` y `embedding_adapter.py` (D-07) |
| `.env.example`, import-linter, CI | Ausentes (D-13, D-11, D-16) |

## 8. Alcance de este levantamiento

Documentación únicamente: **no se modificó ninguna lógica de negocio, comportamiento en ejecución, contrato ni umbral**. Se migró la SAD raíz a [[.ai-wiki/spec-architecture-target]], se crearon los nodos SAD y se añadieron comentarios `Spec anchor` (sin efecto en ejecución). La deuda se registra en [[.ai-wiki/spec-technical-debt]] para futuras ramas.
