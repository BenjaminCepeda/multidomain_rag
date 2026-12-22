# SAD-05 · Pruebas, compuertas de calidad y estado de cobertura

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-legacy-baseline]], [[.ai-wiki/spec-technical-debt]], [[.ai-wiki/spec-local-environment]].

## 1. Compuertas definidas

`pyproject.toml` fija `requires-python >=3.13,<3.14`, `ruff` (línea 100, reglas `E,F,I,B,UP,N,SIM,RUF`), `mypy` estricto sobre `packages = ["src"]` y `pytest` con `testpaths=["tests"]`, `--cov=src --cov-fail-under=80`. `justfile` expone `sync`, `gate` (lint + typecheck), `lint`, `typecheck` y `test`.

Protocolo `AGENTS.md`: ejecutar siempre con `uv run --no-sync`:

```bash
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python -m mypy
uv run --no-sync python -m pytest
```

## 2. Resultado de la línea base (rama `docs/legacy-architecture-baseline`, 2026-12-17)

| Compuerta | Resultado | Evidencia |
|---|---|---|
| `ruff check .` | ✅ | `All checks passed!` |
| `ruff format --check .` | ✅ | `67 files already formatted` |
| `python -m mypy` | ✅ | `Success: no issues found in 46 source files` |
| `python -m pytest` | ⚠️ **ROJA** | `147 passed, 5 warnings`, `ERROR: Coverage failure: total of 69 is less than fail-under=80`, `TOTAL 2750 stmts / 843 miss / 69% (69.35%)` |

Las 147 pruebas pasan; la compuerta falla **solo** por cobertura global. No hay errores de test ni de importación.

## 3. Inventario de pruebas (14 archivos, 147 casos)

| Módulo | Casos | Foco |
|---|---|---|
| `tests/unit/application/test_ingest_manual.py` | 4 | validación de rutas, dedupe, agregación de resultados |
| `tests/unit/application/test_manage_sources.py` | 5 | listado, borrado, purga y guardias de ruta |
| `tests/unit/application/test_orchestrate_agent.py` | 32 | router, intención visual, evidencia, fallbacks, citas, telemetría |
| `tests/unit/domain/test_citation_renderer.py` | 15 | marcadores genéricos, colas truncadas, fallback sin fuente |
| `tests/unit/domain/test_document.py` | 3 | `ManualChunk.embedding_input` |
| `tests/unit/domain/test_embedding.py` | 3 | validación de `EmbeddingVector` |
| `tests/unit/domain/test_file_fingerprint.py` | 3 | SHA-256 incremental y validación de bloque |
| `tests/unit/domain/test_ids.py` | 7 | UUID5, `ChunkId.build`, `from_content`, `stable_point_id` |
| `tests/unit/domain/test_telemetry.py` | 4 | `PhaseTimings`, `TurnTrace.format_line` |
| `tests/unit/domain/test_visual_intent.py` | 17 | señales multilingües, supresión de definiciones, confianza |
| `tests/unit/infrastructure/test_local_llm_adapter.py` | 28 | router HTTP/circuit, payloads, presupuestos, visión, métricas |
| `tests/unit/infrastructure/test_pymupdf_adapter.py` | 7 | chunks visuales y derivados (con mocks) |
| `tests/unit/infrastructure/test_qdrant_payload.py` | 6 | construcción de payload y punto determinista |
| `tests/unit/infrastructure/test_settings.py` | 13 | defaults, límites y propiedades de rutas |

**No existe** `tests/integration/` ni suite end-to-end (D-10).

## 4. Cobertura por módulo (reporte `pytest --cov=src`)

| Módulo | Stmts | Miss | Cover |
|---|---:|---:|---:|
| `application/dtos/*` | 52 | 0 | 100% |
| `application/use_cases/ingest_manual.py` | 162 | 42 | 74% |
| `application/use_cases/manage_sources.py` | 79 | 15 | 81% |
| `application/use_cases/orchestrate_agent.py` | 376 | 32 | 91% |
| `domain/models/*` (excepto `ids.py`) | 93 | 0 | 100% |
| `domain/models/ids.py` | 38 | 4 | 89% |
| `domain/ports/audio_service.py` | 14 | 14 | **0%** |
| `domain/services/citation_renderer.py` | 83 | 1 | 99% |
| `domain/services/visual_embedding.py` | 29 | 5 | 83% |
| `domain/services/visual_intent.py` | 49 | 0 | 100% |
| `infrastructure/adapters/embedding_adapter.py` | 53 | 38 | 28% |
| `infrastructure/adapters/local_llm_adapter.py` | 579 | 107 | 82% |
| `infrastructure/adapters/pymupdf_adapter.py` | 376 | 62 | 84% |
| `infrastructure/adapters/qdrant_adapter.py` | 228 | 141 | 38% |
| `infrastructure/adapters/stt_adapter.py` | 54 | 54 | **0%** |
| `infrastructure/composition/root.py` | 35 | 35 | **0%** |
| `infrastructure/config/settings.py` | 61 | 0 | 100% |
| `infrastructure/hardware/device_factory.py` | 76 | 36 | 53% |
| `presentation/ui_state_presenter.py` | 18 | 18 | **0%** |
| `presentation/web_app.py` | 238 | 238 | **0%** |
| **TOTAL** | **2750** | **843** | **69.35%** |

Los mayores huecos son `web_app.py`, `qdrant_adapter.py`, `stt_adapter.py`, `embedding_adapter.py`, `device_factory.py`, `composition/root.py` y `ui_state_presenter.py`.

## 5. Decisión sobre la brecha (registro transaccional)

El Arquitecto fue consultado antes de continuar porque la brecha entra en tensión con el entregable "superar compuertas". Decisión (2026-12-17): **documentar y no remediar en esta rama**. No se añaden pruebas, no se baja `--cov-fail-under` y no se toca lógica. La compuerta `pytest` queda roja de forma conocida y trazable bajo D-01 en [[.ai-wiki/spec-technical-debt]].

## 6. Trabajo pendiente sugerido (no ejecutado)

1. Pruebas de caracterización para `composition/root.py`, `ui_state_presenter.py`, `stt_adapter.py` y `device_factory.py` (sin librerías pesadas, mediante fakes).
2. Pruebas de `qdrant_adapter.py` con cliente en memoria para cubrir `search`, `clear`, `list_sources` y `delete_by_source`.
3. Pruebas de contrato de UI con `gradio` en modo nulo para los manejadores de `web_app.py`.
4. Suite de integración con Qdrant local y LLM HTTP simulado; smoke test de ingesta + consulta.
5. Solo entonces, reevaluar el umbral 80% global vs. un umbral por capa `domain/application` (cambio de política requiere aprobación arquitectónica).

Este nodo se actualizará en la rama que cierre D-01; la matriz [[.ai-wiki/00-spec-matrix]] debe reflejar el nuevo resultado en la misma iteración.

## 7. Estado vigente (estabilización P0, rama `fix/visual-enrichment-p0-stabilization`)

Las secciones 2–6 documentan la línea base histórica. Estado tras preflight de roles y estado de servicio pasivo:

| Compuerta | Resultado | Evidencia |
|---|---|---|
| `uv run --no-sync ruff check .` | ✅ | `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ | `111 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ | `Success: no issues found in 57 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ | `264 passed, 6 warnings`, cobertura **84.19% >= 80%** |
| `just gate` | ✅ | `Gate estructural completo en verde.` |

Cobertura nueva: `service_status`, `UIStatePresenter`, preflight/abort fail-fast VLM, cap de workers, estabilización P0 (`VisualEnrichmentGuard`, `VisualEnrichmentTelemetry`, aborto global sin persistencia parcial, ahorro latencial y zero-leak; ver [[.ai-wiki/spec-phase1-p0-audit]]) y Fase 1 caché determinista (`IVisualEnrichmentCache`, `InMemoryVisualEnrichmentCache`, `test_ingest_manual_cache.py`): reutilización intra-lote/entre corridas, invalidación por versión de política y transformación, bloqueo de estados degradados, aislamiento por tenant, degradación segura ante fallo de caché, compatibilidad con corte temprano y resumen con contadores cerrados. Sin Qdrant/LM Studio reales.

## 8. Estado vigente (Fase 2 P1, rama `feat/adaptive-visual-enrichment-p1`)

| Compuerta | Resultado | Evidencia |
|---|---|---|
| `uv run --no-sync ruff check .` | ✅ | `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ | `115 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ | `Success: no issues found in 58 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ | `277 passed, 6 warnings`, cobertura **84.56% >= 80%** |
| `just gate` | ✅ | `Gate estructural completo en verde.` |

Cobertura añadida en P1: `VisualEnrichmentPacer` (promedio móvil de inferencias efectivas, decisión acotada por incremento, presupuesto por lote, tenant isolation, inactividad con latencia estable), telemetría de cuadratura (`accounting=square|mismatch`, `unaccounted`, `aborted_pending`, motivos de enfriamiento de taxonomía cerrada) y orquestación de `IngestManualUseCase` (orden plan→guarda→caché→enfriamiento→inferencia→telemetría, `record_eligible_skip` sin doble conteo, prevalencia del aborto global `scope=batch`, ventanas acotadas y reanudación desde caché sin re-enriquecimiento). Informe único y evidencia comparativa en [[.ai-wiki/spec-phase2-p1-audit]].

## 9. Estado vigente (Fase 2 P2, rama `feat/phase2-p2-resilience-identity-windows`)

| Compuerta | Resultado | Evidencia |
|---|---|---|
| `uv run --no-sync ruff check .` | ✅ | `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ | `119 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ | `Success: no issues found in 59 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ | `292 passed, 6 warnings`, cobertura **85.17% >= 80%** |
| `just gate` | ✅ | `Gate estructural completo en verde.` |

Cobertura añadida en P2: identidad y admisión (`VisualEnrichmentAdmission`, `VisualEnrichmentCheckpoint`, `plan_artifact_cleanup` con `exclude` y hermetismo de raíz/symlinks), diagnóstico de salud del pacer (`baseline_status`, `abrupt_engine_drop`, calibración 33–43 s y tolerancia a jitter), contadores P2 de telemetría y orquestación de ventanas (`tests/unit/application/test_ingest_manual_p2.py`: unicidad de envío y colapso antes de inferir, `policy_override`, checkpoints con aborto tardío, cuarentena, limpieza protegida y `VISUAL_ENRICHMENT_DIAG` sin rutas). Informe único y evidencia comparativa P1 vs P2 en [[.ai-wiki/spec-phase2-p2-audit]].
