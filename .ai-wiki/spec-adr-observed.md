# SAD-08 · Decisiones arquitectónicas observadas (ADR/OBS)

Decisiones **ya presentes** en el código de la línea base, reconstruidas por inspección (no propuestas). Las decisiones objetivo están en [[.ai-wiki/spec-architecture-target]] §2.6; las divergencias se listan al final.

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-legacy-baseline]], [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-technical-debt]].

| ID | Decisión observada | Evidencia | Motivo inferido |
|---|---|---|---|
| OBS-01 | Inferencia local-first por HTTP sobre LM Studio, sin llamadas a nube | `local_llm_adapter.py`, `.env` | Privacidad y funcionamiento sin red; contrato OpenAI-compatible |
| OBS-02 | Qdrant como único almacén vectorial, con fallback remoto → local | `qdrant_adapter.py.__init__` | Resiliencia en estación local y persistencia simple |
| OBS-03 | Búsqueda híbrida dense (bge-m3) + sparse (BM25) con fusión RRF | `qdrant_adapter.py`: `dense`/`sparse`, `1/(60+rank+1)` | Mejor recall para manuales técnicos con terminología exacta |
| OBS-04 | Identidad determinista: UUID5 por ruta y punto SHA-256 enmascarado a 63 bits | `domain/models/ids.py` | Re-ingesta estable y compatibilidad con serializadores |
| OBS-05 | Router con fail-open y circuit breaker (3 fallos / 60 s) | `local_llm_adapter.py`: `_CircuitBreaker`, `get_orchestrator_decision`; `orchestrate_agent.py` | Un clasificador lento o caído no bloquea el turno |
| OBS-06 | Intención visual determinista en el dominio, con prioridad sobre el router | `domain/services/visual_intent.py`; `orchestrate_agent.py` | Evita que el LLM omita diagramas; señales auditables y sin logging de consulta |
| OBS-07 | Receta canónica separada para embedding visual (`embedding_text` ≤400 chars) | `domain/services/visual_embedding.py`; `ManualChunk.embedding_input` | Evita amplificación por *padding* y mantiene consistencia ingesta/consulta |
| OBS-08 | Derivados visuales (original / visión / miniatura) generados en ingesta | `pymupdf_adapter.py`: `_build_derivatives`, `_encode_vision`, `_encode_thumbnail` | El LLM recibe un payload acotado; la UI conserva la imagen original |
| OBS-09 | Compuerta explícita de modalidad (`attach_images`) y presupuestos duros de payload | `ILLMEngine.generate_response`, `Settings.vision_*` | Evita adjuntar figuras en búsquedas conceptuales y controla memoria local |
| OBS-10 | Telemetría Zero-Log por turno (`TurnTrace`) con códigos de degeneración | `domain/models/telemetry.py`, `orchestrate_agent.py` | Observabilidad sin filtrar contenido de documentos ni consultas |
| OBS-11 | Reparación determinista de citas en el dominio | `domain/services/citation_renderer.py` | Los modelos locales copian etiquetas genéricas o truncan corchetes |
| OBS-12 | Configuración centralizada en `Settings` (pydantic-settings) + `CompositionRoot` único | `infrastructure/config/settings.py`, `composition/root.py`, `main.py` | Una sola fuente de verdad y un único punto de construcción |
| OBS-13 | Aislamiento por archivo y micro-lotes de 250 en ingesta | `ingest_manual.py`, `qdrant_adapter.py` | Un PDF corrupto no aborta el lote; memoria acotada |
| OBS-14 | Purga en cascada con guardia de `data_root` | `manage_sources.py` | El estado vectorial y los artefactos físicos no quedan divergentes |

## Divergencias respecto de los ADR objetivo

| ADR objetivo | Situación real |
|---|---|
| ADR-003 (embedding extraído del repositorio) | Parcial: `IEmbeddingService` existe, pero `QdrantAdapter` aún importa el adaptador y conserva `save_chunks`/`search_similar` (D-08) |
| ADR-004 (idempotencia por ids deterministas) | Parcial: ids deterministas implementados, pero `exists_by_id` es un *stub*; dedupe real por `file_hash` (D-03) |
| ADR-006 (política de ingesta a 50 páginas) | No implementada; el umbral existe en `Settings` pero no se usa (D-05) |
| ADR-005 (config centralizada) | Parcial: tres `os.getenv` fuera de `Settings` (D-07) |

Las decisiones aquí registradas son descriptivas; cualquier cambio de ellas requiere un nuevo ADR aprobado por el Arquitecto y entrada en [[.ai-wiki/00-spec-matrix]].

## Acuerdos objetivo relacionados (no observados en código)

- [[.ai-wiki/spec-architecture-target]] §2.7 — dos modelos (chat/visión) con exclusión mutua y presupuesto 32 GB RAM.
- [[.ai-wiki/spec-multimodal-flows]] §8 — optimización de contexto visual y tipos visuales ampliados.
- [[.ai-wiki/spec-contracts-schemas]] §10 — contratos esperados (clasificación visual, ciclo de vida de modelos, trazabilidad).
