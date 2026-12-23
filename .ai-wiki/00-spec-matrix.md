# 00 · Matriz de Especificaciones (SAD Registry)

Matriz de trazabilidad obligatoria definida en `AGENTS.md`. Toda modificación de código debe estar anclada aquí **antes** de ejecutarse. Esta matriz es el índice de la línea base del levantamiento técnico del proyecto legacy.

| ID | Nodo SAD | Estado | Tipo | Alcance | Anclas de código | Verificación |
|---|---|---|---|---|---|---|
| SAD-00 | [[.ai-wiki/00-spec-matrix]] | Activada | Índice / gobernanza | Registro de specs, convención de enlaces y estado de compuertas | `AGENTS.md` | `maas sync .ai-wiki` |
| SAD-01 | [[.ai-wiki/spec-legacy-baseline]] | Ratificada | SAD de estado actual | Arquitectura hexagonal real, capacidades, capas y flujos vigentes | `src/**`, `main.py` | `ruff`, `mypy`, `pytest` |
| SAD-02 | [[.ai-wiki/spec-architecture-target]] | Histórica / objetivo | SAD objetivo v1.0.0 | Estado deseado y hoja de ruta de refactoring (secciones 1–7, 10–13 vigentes; 8–9 desactualizadas) |`src/**` (referencia) | Revisión arquitectónica |
| SAD-03 | [[.ai-wiki/spec-contracts-schemas]] | Ratificada | Contratos y esquemas (Contract-First) | Puertos, VOs, DTOs, errores, esquema Qdrant y contrato LLM | `src/domain/ports/**`, `src/domain/models/**`, `src/application/dtos/**`, `src/infrastructure/adapters/qdrant_adapter.py` | `mypy --strict` |
| SAD-04 | [[.ai-wiki/spec-multimodal-flows]] | Ratificada | Flujos | Ingesta, recuperación textual, evidencia visual, imagen subida, audio y purga de fuentes | `src/application/use_cases/**`, `src/infrastructure/adapters/**`, `src/presentation/web_app.py` | `pytest` |
| SAD-05 | [[.ai-wiki/spec-testing-quality]] | Ratificada (>=80%) | Calidad y pruebas | Inventario de pruebas, umbrales, resultado de compuertas y cobertura | `pyproject.toml`, `justfile`, `tests/**` | `uv run --no-sync python -m pytest` |
| SAD-06 | [[.ai-wiki/spec-technical-debt]] | Abierta (D-01 cerrada) | Deuda técnica | Inventario D-01…D-18 con evidencia y remediación propuesta | `src/**`, `pyproject.toml` | Revisión en cada PR |
| SAD-07 | [[.ai-wiki/spec-local-environment]] | Ratificada | Entorno / estación local | Python 3.13, `uv`, LM Studio, Qdrant local, caché HF, ffmpeg y presupuestos de recursos | `.env`, `pyproject.toml`, `data/**`, `.qdrant_data/**` | Ejecución local |
| SAD-08 | [[.ai-wiki/spec-adr-observed]] | Ratificada | Decisiones observadas | ADR/OBS derivados del código en ejecución y divergencias vs. SAD objetivo | `src/**` | Revisión arquitectónica |
| SAD-09 | [[.ai-wiki/spec-phase1-p0-audit]] | Activada | Informe único de auditoría P0 | Estabilización Fase 1: trazabilidad de repetición/ahorro, corte temprano de lote y evidencia comparativa | `src/domain/services/visual_enrichment_guard.py`, `src/domain/services/visual_enrichment_telemetry.py`, `src/application/use_cases/ingest_manual.py` | `pytest`, `just gate`, `maas check`, evaluación comparativa |
| SAD-10 | [[.ai-wiki/spec-phase2-p1-audit]] | Activada | Informe único de auditoría P1 | Fase 2: contención adaptativa por tendencia de latencia, cuadratura contable y ventanas acotadas/reanudables | `src/domain/services/visual_enrichment_pacer.py`, `src/domain/services/visual_enrichment_telemetry.py`, `src/application/use_cases/ingest_manual.py`, `src/infrastructure/config/settings.py` | `pytest`, `just gate`, `maas check`, evaluación comparativa |
| SAD-11 | [[.ai-wiki/spec-phase2-p2-audit]] | Activada | Informe único de auditoría P2 + adenda P2.1 | Fase 2: resiliencia real, gobernanza de identidad, unicidad de envío, continuidad por ventanas/checkpoints e higiene de artefactos; adenda P2.1: observabilidad de concurrencia/transporte/checkpoint y coherencia de presupuestos de timeout | `src/domain/services/visual_enrichment_pacer.py`, `src/domain/services/visual_enrichment_identity.py`, `src/domain/services/visual_enrichment_telemetry.py`, `src/application/use_cases/ingest_manual.py`, `src/infrastructure/config/settings.py` | `pytest`, `just gate`, `maas check`, evaluación comparativa |
| SAD-12 | [[.ai-wiki/spec-phase3-p3a-persistence]] | Activada | Informe de fase P3.A | Persistencia jerárquica y reentrante: identidad por contenido, manifiesto ventana/sub-lote, contabilidad cuadrática, cuarentena aislada y reanudación determinista | `src/domain/services/hierarchical_persistence.py`, `src/domain/ports/ingestion_manifest.py`, `src/application/use_cases/ingest_manual.py`, `src/infrastructure/persistence/ingestion_manifest.py` | `pytest`, `just gate`, `maas check` | 

## 1. Convención de enlaces

- **Entre nodos:** `wikilink` con doble corchete (el ID es `.ai-wiki/` + el nombre del archivo `.md` sin extensión). Todos los nodos enlazan de vuelta a [[.ai-wiki/00-spec-matrix]], por lo que `maas check` reporta ciclos **por diseño** (wiki bidireccional). No hay enlaces colgantes ni nodos aislados.
- **Entre código y especificación:** cada módulo anclado lleva un comentario `Spec anchor:` seguido del wikilink del nodo; cada nodo SAD incluye su tabla de `Anclas de código`. La dirección código → spec se mantiene en el comentario y la dirección spec → código en la tabla.
- **Sin Markdown disperso:** el único `.md` fuera de `.ai-wiki/` es `README.md` (documentación para humanos) y `AGENTS.md` (gobernanza). La SAD raíz fue migrada a [[.ai-wiki/spec-architecture-target]].

## 2. Estado de compuertas (línea base vigente, `develop` post Fase 3 / trabajo Fase 4)

| Compuerta | Comando | Resultado |
|---|---|---|
| Lint | `uv run --no-sync ruff check .` | ✅ `All checks passed!` |
| Formato | `uv run --no-sync ruff format --check .` | ✅ `ruff format --check` en verde |
| Tipado | `uv run --no-sync python -m mypy` | ✅ `Success` (mypy estricto) |
| Pruebas + cobertura | `uv run --no-sync python -m pytest -q` | ✅ **344/344 pruebas pasan**, cobertura **85.92% >= 80%** (estado vigente P3.A; ver [[.ai-wiki/spec-testing-quality]] §8, [[.ai-wiki/spec-phase3-p3a-persistence]] y `MEMORY.md`) |

Notas:
- D-01 cerrada en `feat/test-coverage-80` (cobertura >=80%). Ver [[.ai-wiki/spec-testing-quality]] y [[.ai-wiki/spec-technical-debt]].
- Fases 1–4 implementadas y mergeadas: contexto visual corto/cercano (Fase 1), clasificación conservadora + ciclo de vida/exclusión mutua (Fase 2), representación estructurada determinista por tipo con degradación trazable + E2E D-10 con dobles (Fase 3), ruta VLM desde píxeles (Fase 4).
- Modelo oficial de visión (confirmado): `qwen2.5-vl-7b-instruct` (`Qwen2.5 VL 7B Instruct - Q4_K_M`, `n_ctx=8192`, concurrencia 1, Flash Attention ON) en `.env` como `LLM_MODEL_VISION`; chat `qwen3-14b`; exclusión mutua manual/presupuesto 32 GB WSL. Fase 4 integra ruta VLM sobre contrato Fase 3 con degradación trazable.
- Corrección smoke 2026-12-21 (SAD-03 §10.4/§10.5, SAD-04 §8.5): wiring explícito de `llm_engine` desde `CompositionRoot` bajo `ingest_vlm_enrichment_enabled`, enriquecimiento de figuras degradadas y escalado de evidencia visual en `buscar_manual` con dobles deterministas D-10.
- Revisión v1.0.0 (SAD-03 §10.7, SAD-04 §8.6): contrato congelado de elegibilidad VLM independiente de degradación/contexto, artefacto canónico con precedencia derivado de visión → original, taxonomía cerrada de omisión/degradación, versión de política `1.1.0` para reingesta/invalidación y aislamiento MaaS. Ancla: `src/domain/services/visual_enrichment_policy.py`.
- Estado de compuertas al cierre de la revisión: `ruff` ✅ · `format` ✅ (98 archivos) · `mypy` ✅ (52 archivos fuente) · `pytest` ✅ (227/227, 83.34%) · `just gate` ✅.
- Cierre v1.0.0 (SAD-03 §10.8, SAD-04 §8.7, SAD-07): estado de servicio con disponibilidad independiente por rol (pasiva, sin inferencia/cambio de rol), preflight fail-fast de ingesta cuando VLM habilitado y roles no disponibles/precheck fallido, y coherencia `queue_timeout >= vision_read_timeout` bajo concurrencia efectiva 1. Anclas: `src/domain/models/service_status.py`, `src/presentation/ui_state_presenter.py`, `src/application/use_cases/ingest_manual.py`.
- Cierre v1.0.0 contención (SAD-03 §10.8, SAD-04 §8.7): abort fail-fast ante `vlm_unavailable`/`vlm_timeout`/`vision_unsupported` sostenidos durante enriquecimiento (sin corpus parcial) y cap de 1 worker de ingesta cuando VLM habilitado para evitar contención de cola sobre semáforo serial. Ancla: `IngestManualUseCase._enrich_visual_chunks`/`_effective_max_workers`.
- Fase 1 caché visual (SAD-03 §10.9, SAD-04 §8.8): caché determinista de enriquecimiento visual desacoplada (nuevo puerto `IVisualEnrichmentCache`), particionada por tenant, versionada por identidad de activo derivado + política + transformación; no reutiliza estados degradados/no deterministas; fallos de caché degradan a miss con log controlado. Anclas: `src/domain/ports/visual_enrichment_cache.py`, `src/domain/services/visual_enrichment_policy.py`, `src/application/use_cases/ingest_manual.py`.

## 3. Regla de cambio

1. Crear rama desde `develop` (`docs/`, `feat/`, `fix/`, `chore/`).
2. Crear/actualizar el nodo SAD correspondiente y registrarlo en esta matriz.
3. Escribir/ajustar pruebas primero (TDD Red→Green→Refactor).
4. Ejecutar las cuatro compuertas con `uv --no-sync`.
5. Sincronizar `maas` y actualizar `MEMORY.md` (+ `README.md` si aplica).
6. `push` de la rama; el Arquitecto crea y fusiona el PR.

## 4. Navegación

[[.ai-wiki/spec-legacy-baseline]] · [[.ai-wiki/spec-architecture-target]] · [[.ai-wiki/spec-contracts-schemas]] · [[.ai-wiki/spec-multimodal-flows]] · [[.ai-wiki/spec-testing-quality]] · [[.ai-wiki/spec-technical-debt]] · [[.ai-wiki/spec-local-environment]] · [[.ai-wiki/spec-adr-observed]]

- Validación empírica Fase 1 (`data/smoke_test`, 2 PDFs, 261 chunks, 119 elegibles, VLM stub sin latencia): corrida 1 `elapsed_s=3.77`, `vlm_calls=58`, `cache_hits=61`, `cache_misses=58`, `degraded=1` (0.84%), `cache_store_skipped_degraded=1`; corrida 2 `elapsed_s=3.81`, `vlm_calls=59` (58 hits + 1 reintento del degradado, no cacheado), `cache_hits=118`, `cache_misses=1`. Sin degradación por indisponibilidad; preflight, exclusión mutua y corte temprano preservados. Línea base previa sin caché: 119 llamadas VLM por corrida.
- Estabilización P0 (SAD-03 §10.10, SAD-04 §8.9, SAD-09): guarda de indisponibilidad por inquilino/lote con reutilización neutral, telemetría de repetición vs inferencia efectiva y ahorro estimado, resumen único agregado (incl. `action=aborted`) y aborto global sin persistencia parcial.
- Informe único P0 (SAD-09): diagnóstico pre-P0, guarda por inquilino/lote con reutilización neutral, telemetría de repetición/inferencia/ahorro, resumen único `completed|aborted` y evidencia comparativa (degradaciones, ahorro, latencia, corte temprano sin persistencia parcial).
- Fase 2 (P1, SAD-03 §10.11, SAD-04 §8.10, SAD-10): `VisualEnrichmentPacer` (promedio móvil por tenant de inferencias efectivas, enfriamiento acotado por incremento observado, presupuesto por lote), cuadratura contable `accounting=square|mismatch`, telemetría de motivo/duración de enfriamiento y ventanas acotadas alineadas con `ingestion_batch_size_extended`.
- Cierre Fase 2 (P1, SAD-03 §10.11, SAD-04 §8.10, SAD-10, [[.ai-wiki/spec-phase2-p1-audit]]): `VisualEnrichmentPacer` con promedio móvil por tenant de inferencias efectivas y enfriamiento acotado antes de fallos ciegos; cuadratura contable `accounting=square|mismatch` con `aborted_pending` y telemetría de motivo/duración; ventanas acotadas alineadas con `ingestion_batch_size_extended` con persistencia diferida y reanudación sin re-enriquecimiento; evaluación comparativa P0 vs P1 sobre `data/smoke_test`. Compuertas: 277/277, 84.56%.
- Fase 2 (P2, SAD-03 §10.12, SAD-04 §8.11, SAD-11): recalibración a escala de decenas de segundos con diagnóstico de salud (`baseline`, `abrupt_engine_drop`), admisión y deduplicación por identidad canónica con unicidad de envío y `policy_override`, checkpoints atómicos por ventana con cuarentena de degradados, higiene de derivados huérfanos y correlación opaca con diagnóstico opt-in.
- Adenda P2.1 (SAD-11 §5, SAD-03 §10.10/§10.12, SAD-07): `INGEST_CONFIG` explicita configurado/efectivo/origen (`vlm_serial_guard` vs. ajustes) sin retirar el guardrail VLM; `LLMCallMetrics` y el resumen separan cola/rol/transporte y consolidación de checkpoint bajo taxonomía Zero-Log; presupuestos alineados al bloque vigente (visión 120 s, cola 120 s, texto/generación 300 s) con `effective_generation_read_timeout_seconds`. Compuertas: 308/308, 85.44%.
- Fase P3.A (SAD-12, [[.ai-wiki/spec-phase3-p3a-persistence]]): persistencia jerárquica y reentrante (cabecera → ventana → sub-lote → unidad) con identidad determinista por contenido, puertos segregados (`IManifestLifecycle`/`ICheckpointRegistry`/`IManifestIntegrityVerifier`), contabilidad cuadrática por unidad persistida, cuarentena aislada y reanudación sin re-enriquecer unidades comprometidas. Compuertas: 344/344, 85.92%.
