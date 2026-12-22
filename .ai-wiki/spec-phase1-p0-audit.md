# SAD-09 · Informe único de auditoría y trazabilidad — Estabilización Fase 1 (P0)

Nodo de cierre único de la orden de arquitectura P0. Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]] §10.10, [[.ai-wiki/spec-multimodal-flows]] §8.9, [[.ai-wiki/00-spec-matrix]], [[.ai-wiki/spec-testing-quality]] §7. Estado: **Cerrada** (`fix/visual-enrichment-p0-stabilization`, rama creada desde `develop`).

## 1. Diagnóstico de regresión (línea base pre-P0)

Evaluación controlada sobre `data/smoke_test` (2 PDFs, 261 chunks, 119 elegibles; VLM stub con latencia sintética de 0.08 s por timeout de indisponibilidad y caché parcial deliberada):

| Escenario degradado | Corte temprano | Llamadas VLM | Degradaciones | Persistencia | Resúmenes | Latencia total |
|---|---|---:|---:|---|---|---:|
| Caché parcial 80% | ❌ No abortó (hits reiniciaban la racha) | 16 | 16 (`vlm_unavailable`) | `upserts=2` (corpus degradado persistido) | 2 por documento, sin `action=aborted` | 6.77 s |
| Caché parcial 50% | ⚠️ 2 abortos locales (uno por documento) | 4 | 4 | `upserts=0` | 0 (sin resumen en ruta de aborto) | 6.36 s |

Causas raíz: (a) racha `consecutive_unavailable` local a cada documento y reiniciada por los hits de caché; (b) ausencia de verificación de guarda antes de abrir ventanas de espera VLM en piezas no cacheadas; (c) `enriched` agregaba reutilización e inferencia efectiva sin distinguirlas ni auditar ahorro/latencia; (d) sin resumen agregado ni traza `source` en la ruta de aborto.

## 2. Solución y anclas de código (SAD, ISP y capas)

| Módulo | Responsabilidad | Spec anchor |
|---|---|---|
| `src/domain/services/visual_enrichment_guard.py` | Máquina de estados de indisponibilidad sostenida, particionada por `tenant_id`; **solo** inferencia efectiva actualiza la racha; reutilización neutral; `check_before_inference` falla antes de abrir la ventana VLM | [[.ai-wiki/spec-contracts-schemas]] §10.10 · [[.ai-wiki/spec-multimodal-flows]] §8.9 |
| `src/domain/services/visual_enrichment_telemetry.py` | Contadores cerrados y latencias por tenant/lote: `reused`, `inferred`, `degraded`, `enriched=reused+inferred`, `vlm_calls`, `reuse_ms`, `inference_ms`, `degraded_ms`, `reuse_saved_ms`, `reference_inference_ms`; resumen único Zero-Log con `action=completed\|aborted` | [[.ai-wiki/spec-contracts-schemas]] §10.10 · [[.ai-wiki/spec-multimodal-flows]] §8.9 |
| `src/application/use_cases/ingest_manual.py` | Coordinación por lote (plan → caché → guarda → inferencia → telemetría); guarda y telemetría compartidas entre archivos del lote; aborto global fail-fast sin persistencia parcial; referencia de latencia por inquilino para estimar ahorro en corridas 100% calientes | [[.ai-wiki/spec-multimodal-flows]] §8.5/§8.6/§8.9 · [[.ai-wiki/spec-contracts-schemas]] §10.7/§10.10 |

Fronteras preservadas: sin cambios en `ILLMEngine`, `IVisualEnrichmentCache` ni `CompositionRoot`; serialización efectiva a 1 worker con VLM habilitado, exclusión mutua de modelos pesados, preflight de roles y no reutilización de estados degradados intactos.

## 3. Evidencia comparativa post-P0

Mismo corpus y stub que la línea base (latencia sintética 0.02 s por inferencia efectiva, 0.08 s por timeout de indisponibilidad):

### 3.1 Repetición, inferencia efectiva y ahorro (VLM disponible)

| Corrida | `reused` | `inferred` | `enriched` | `degraded` | `vlm_calls` | `inference_ms` | `reuse_ms` | `reuse_saved_ms` | `elapsed_s` | Resúmenes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 (fría) | 61 | 57 | 118 | 1 | 58 | 1170.3 | 12.1 | 1252.4 | 8.11 | 1 (`completed`) |
| 2 (caliente) | 118 | 0 | 118 | 1 | 1 (reintento del degradado) | 0.0 | 9.8 | 2422.8 (ref. 20.5 ms) | 5.88 | 1 (`completed`) |

Antes de P0, `enriched=118` mezclaba 61 reutilizaciones con 57 inferencias en la corrida fría y 118 reutilizaciones con 1 reintento degradado en la caliente, sin latencia desagregada ni estimación de ahorro.

### 3.2 Corte temprano frente a la corrida degradada

| Escenario degradado | Antes P0 | Después P0 | Delta |
|---|---|---|---|
| Caché parcial 80% | Sin aborto · 16 llamadas VLM · 16 degradaciones · `upserts=2` · 2 resúmenes | `action=aborted` · 2 llamadas VLM · 2 degradaciones · `upserts=0` · 1 resumen (`reused=5`, `degraded_ms=160.7`) | **−14 ventanas de espera (−87.5%)**, 0 persistencia parcial, auditoría única |
| Caché parcial 50% | 2 abortos locales · 4 llamadas VLM · 0 resúmenes | 1 aborto `scope=batch` · 2 llamadas VLM · 1 resumen `action=aborted` | **−2 ventanas de espera (−50%)**, alcance de lote coherente |

En ambos escenarios la telemetría de aborto publica `degrade_reasons=vlm_unavailable:2`, `cache_store_skipped_degraded=2` y `enriched` sin contar degradados. No se indexó ningún corpus parcialmente enriquecido.

## 4. TDD, compuertas y auditoría de seguridad

- **RED → GREEN → REFACTOR:** nuevas pruebas en `tests/unit/domain/test_visual_enrichment_guard.py`, `tests/unit/domain/test_visual_enrichment_telemetry.py` y `tests/unit/application/test_ingest_manual_p0.py` (reutilización neutral en la racha, aborto de lote con `upserts=0`, resumen único `completed|aborted`, `source=cache|vlm`, ahorro estimado por inquilino, aislamiento de guarda y zero-leak).
- **Compuertas:** `ruff check .` ✅ · `ruff format --check .` ✅ (111 archivos) · `mypy` ✅ (57 fuentes) · `pytest -q` ✅ **264/264**, cobertura **84.19% >= 80%** · `just gate` ✅.
- **Zero-leak y aislamiento:** todos los campos de `VISUAL_ENRICHMENT`, `VISUAL_ENRICHMENT_CACHE` y `VISUAL_ENRICHMENT_SUMMARY` pertenecen a taxonomías cerradas; sin rutas, hashes crudos, prompts, endpoints, IDs de modelo ni contenido. Guarda, caché, telemetría y referencia de latencia particionadas por `tenant_id`.
- **Grafo `maas`:** `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag sync .ai-wiki` + `check`; 10 nodos, sin enlaces colgantes ni nodos aislados (ciclos por wikilinks bidireccionales, por diseño).

## 5. Trazabilidad

Especificación → código → prueba → evidencia: §10.10/§8.9 → `visual_enrichment_guard.py`, `visual_enrichment_telemetry.py`, `ingest_manual.py` → `test_visual_enrichment_guard.py`, `test_visual_enrichment_telemetry.py`, `test_ingest_manual_p0.py` → sección 3 de este nodo. Registro transaccional en `MEMORY.md` y guía humana en `README.md`.
