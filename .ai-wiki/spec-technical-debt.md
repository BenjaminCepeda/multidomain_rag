# SAD-06 · Registro de deuda técnica (levantamiento)

Estado: **abierta**. Inventario derivado de la inspección de la línea base; ninguna entry fue remediada en esta rama (documentación pura). Severidad: `Alta` = afecta corrección o compuerta; `Media` = afecta mantenibilidad/contrato; `Baja` = higiene documental.

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-legacy-baseline]], [[.ai-wiki/spec-testing-quality]], [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-local-environment]].

| ID | Sev. | Hallazgo | Evidencia | Impacto | Remediación sugerida |
|---|---|---|---|---|---|
| D-01 | ~~Alta~~ **Cerrada** | Cobertura global elevada de 69.35% a 83.09% con 30 pruebas nuevas (177/177 verdes) | `pyproject.toml` `[tool.pytest.ini_options]`; [[.ai-wiki/spec-testing-quality]] | Compuerta de entrega roja | Pruebas de caracterización; ver plan en [[.ai-wiki/spec-testing-quality]] |
| D-02 | Alta | `IVectorRepository.search(..., min_score)` ignora el parámetro | `qdrant_adapter.py:197` (firma) y cuerpo sin filtro por score | Umbral de relevancia ineficaz; ruido en prompts | Aplicar filtro sobre score RRF/vectorial o documentar semántica del parámetro |
| D-03 | Alta | `exists_by_id()` devuelve siempre `False` | `qdrant_adapter.py:314` | No hay idempotencia real por `ChunkId`; contrato incumplido | Implementar consulta por id determinista; evaluar con D-05 |
| D-04 | Media | La rama sparse consulta con `SparseTextEmbedding.embed([""])` | `qdrant_adapter.py:228` | Aporta ruido BM25 vacío a la fusión RRF | Embeder la consulta real o desactivar sparse en búsqueda |
| D-05 | Alta | Políticas de ingesta y checkpointing no implementadas aunque la UI expone `auto/normal/extended` | `web_app.py:184`, `ingest_manual.py`, `settings.ingestion_*` | Selector engañoso; sin streaming para documentos grandes | Implementar `IIngestionPolicy` + selector o retirar el control de la UI |
| D-06 | Media | `IngestionRequestDTO.force_reindex` y `policy_override` no se consumen | `ingestion_dtos.py:9-10`, `ingest_manual.py` | Contrato de DTO con campos inertes | Cablearlos o eliminarlos del DTO con ADR |
| D-07 | Media | `os.getenv` fuera de `Settings` | `device_factory.py:109-110` (`ORT_INTRA_THREADS`, `ORT_INTER_THREADS`), `embedding_adapter.py:36` (`HF_MODEL_CACHE`) | Configuración fragmentada; rompe regla SAD | Mover las tres variables a `Settings` |
| D-08 | Media | Inversión de dependencias incompleta: casos de uso importan `Settings`; `qdrant_adapter` importa `SentenceTransformerEmbeddingAdapter` y expone `save_chunks`/`search_similar` | `ingest_manual.py`, `orchestrate_agent.py`, `manage_sources.py`, `qdrant_adapter.py:23,400-406` | Acoplamiento aplicación↔infraestructura y repositorio↔embedding | Inyectar parámetros tipados; migrar helpers a un adaptador de compatibilidad |
| D-09 | Media | Audio no llega al orquestador; TTS no implementado; `listen()` lanza excepción | `web_app.py:33-56`, `stt_adapter.py:52-59` | Capacidad de voz incompleta frente a la visión general del producto | Definir flujo de audio→DTO o documentar alcance "texto a partir de voz" |
| D-10 | Alta | Sin `tests/integration/` ni smoke end-to-end | `tests/**` | No se valida la composición real (Qdrant + LLM + embeddings) | Añadir integración con dobles HTTP y Qdrant local |
| D-11 | Media | Regla de dependencias no verificada automáticamente (sin import-linter) | `pyproject.toml` | Violaciones como D-08 no fallan CI | Añadir herramienta de arquitectura y gate |
| D-12 | Baja | La SAD objetivo describe un estado "current" obsoleto (sin tests, `requirements.txt`, sin `Settings`) | [[.ai-wiki/spec-architecture-target]] §§8–9 | Riesgo de usar la sección 8 como línea base | Mantener el banner de advertencia y actualizar al cerrar las fases |
| D-13 | Baja | No existe `.env.example` pese a la SAD objetivo | raíz del repo | Arrance manual del entorno propenso a errores | Publicar plantilla sin secretos |
| D-14 | Baja | `fastembed` y `onnxruntime` se importan pero no se declaran como dependencias directas | `qdrant_adapter.py:54`, `device_factory.py:40,68,106`; `pyproject.toml` | Dependencias transitivas frágiles | Declararlas explícitamente o eliminar el uso opcional |
| D-15 | Media | `pydub` exige el binario del sistema `ffmpeg` | `web_app.py:43`, `pyproject.toml` (comentario STT) | Fallo silencioso de normalización en estaciones sin ffmpeg | Verificar ffmpeg en arranque y degradar con mensaje claro |
| D-16 | Media | No hay workflows de CI (`.github/` ausente) | raíz del repo | Las compuertas solo se ejecutan localmente | Añadir workflow con las cuatro compuertas |
| D-17 | Media | `data/` y `.qdrant_data/` se ignoran; no hay semilla reproducible de corpus | `.gitignore` | Dificulta reproducir hallazgos y pruebas E2E | Documentar fixture mínimo en wiki (sin subir PDFs) |
| D-18 | Baja | `README.md` no documenta arranque, comandos `uv`, ni estado de compuertas | `README.md` previo | Documentación para humanos insuficiente | Ampliado en esta rama; mantener sincronizado |

## Notas de priorización

- Bloquean la compuerta de entrega: D-01.
- Afectan corrección funcional observable: D-02, D-03, D-04, D-05.
- Afectan la arquitectura hexagonal declarada: D-07, D-08, D-11.
- El resto son de higiene, reproducibilidad o cobertura de capacidades.

Toda remediación debe crear su propio nodo/actualización en [[.ai-wiki/00-spec-matrix]] y seguir TDD; este registro se actualiza en la misma iteración en que se cierre cada ID.
