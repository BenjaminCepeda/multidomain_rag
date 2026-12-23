# SAD-13 · Fase P3.B: carril visual desacoplado y QA sin VLM

Nodo de la orden P3.B. Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3a-persistence]] (SAD-12) y [[.ai-wiki/00-spec-matrix]]. Rama `feat/phase3-p3b-decoupled-visual-lane` desde `develop` @ `f35f564` (P3.A mergeado, PR #61).

## 1. Objetivo y diagnóstico

En P3.A la persistencia es reentrante, pero el enriquecimiento visual sigue acoplado a la ingesta: la ventana espera al VLM, un degradado la pone en cuarentena y el corpus base queda retenido. Además, la consulta no distingue un fragmento visual consolidado de uno sin transcripción: el modelo podría inferir a partir de una representación ausente. P3.B separa el carril base del visual diferido y propaga la cobertura parcial al contrato de respuesta sin invocar visión en QA.

## 2. Invariantes de dominio

- **Estados de madurez para consulta y re-enriquecimiento (cerrados):** `consolidated`, `pending`, `deferred`, `quarantined`, `not_applicable`. Solo `consolidated` acredita transcripción visual para síntesis.
- **Cobertura por fragmento:** un fragmento visual está cubierto si su estado es `consolidated` o, por compatibilidad, si porta una representación VLM vigente y ningún estado pendiente. La cobertura del documento agrega: `complete` (ningún visual recuperado pendiente), `partial` (al menos uno) o `not_applicable` (sin visuales recuperados).
- **Invariante de no inferencia:** un fragmento visual pendiente nunca se presenta como transcripción consolidada; se anota explícitamente en el contexto y se cuenta en la respuesta.
- **Promoción:** una unidad solo pasa a `consolidated` después de re-indexar su representación; una degradación la deja `pending` (reanudable) y una imposibilidad estructural la marca `quarantined` o `not_applicable` con motivo cerrado.
- **Aislamiento:** toda selección, promoción, deduplicación y caché verifica `tenant_id`; jamás reutiliza unidades o estados de otro tenant.

## 3. Puertos segregados (ISP)

| Puerto | Operaciones | Consumidor |
|---|---|---|
| `IPendingVisualSelector` | `list_pending(tenant_id, limit)` | Enriquecimiento diferido |
| `IVisualStatePromoter` | `promote(tenant_id, chunk_ids, state)` | Enriquecimiento diferido |
| `IVisualCoverageReader` | `coverage(chunks)` | Síntesis QA |

La ingesta base no depende de estos puertos; la consulta no depende de selección ni promoción.

## 4. Capas y componentes

| Módulo | Responsabilidad | Spec anchor |
|---|---|---|
| `src/domain/services/visual_coverage.py` | Taxonomía cerrada, marcado de estado por fragmento, evaluación de cobertura por fragmento/documento y lector de metadatos por defecto | [[.ai-wiki/spec-contracts-schemas]] · [[.ai-wiki/spec-multimodal-flows]] |
| `src/domain/ports/visual_enrichment_ledger.py` | Interfaces segregadas de selección, promoción y cobertura | [[.ai-wiki/spec-contracts-schemas]] |
| `src/application/use_cases/ingest_manual.py` | Modo de ingesta base diferida: sin VLM, sin preflight de visión y sin contención serial; persiste metadatos visuales y estados pendientes; el corpus base siempre se consolida | [[.ai-wiki/spec-multimodal-flows]] |
| `src/application/use_cases/enrich_pending_visual.py` | Flujo reentrante: selecciona pendientes por tenant, respeta el guardia serial y el pacer, re-indexa solo unidades modificadas, promueve estado y registra sub-lote en el manifiesto P3.A; fallos dejan unidades pendientes | [[.ai-wiki/spec-multimodal-flows]] · [[.ai-wiki/spec-phase3-p3a-persistence]] |
| `src/application/use_cases/orchestrate_agent.py` | QA exclusivamente textual sobre lo consolidado: anota fragmentos pendientes, calcula cobertura y la propaga al DTO; no invoca visión en la ruta estándar | [[.ai-wiki/spec-multimodal-flows]] §8.5/§8.6 |
| `src/application/dtos/agent_dtos.py` | Campos de cobertura visual con default compatible (`visual_coverage`, `pending_visual_chunks`) | [[.ai-wiki/spec-contracts-schemas]] |
| `src/infrastructure/adapters/qdrant_adapter.py` | Payload con tenant y estado visual; selección de pendientes por filtro tenant+estado; promoción verificada por tenant; deduplicación por hash consciente de tenant con compatibilidad legada | [[.ai-wiki/spec-local-environment]] |
| `src/infrastructure/composition/root.py` | Cableado del flujo diferido y del lector de cobertura | [[.ai-wiki/spec-architecture-target]] |

## 5. Resiliencia y restricciones operativas

- La ingesta base diferida nunca espera al VLM ni aborta por indisponibilidad visual; los estados pendientes quedan persistidos.
- El flujo diferido conserva semáforo 1 y exclusión mutua de modelos pesados, y aplica enfriamiento acotado antes de inferir.
- Un fallo de persistencia o de promoción deja la unidad pendiente y el lote parcial; no invalida la disponibilidad del corpus base.
- La reanudación usa la identidad de corrida diferida por tenant y el plan de reanudación de P3.A para omitir unidades ya comprometidas.

## 6. Zero-Log

Trazas de selección, omisión, promoción y cobertura solo con contadores, duraciones y taxonomías cerradas; sin rutas, hashes crudos, prompts, payloads, IDs de modelo ni contenido documental.

## 7. Estrategia TDD y evidencia

- **Dominio:** cobertura completa/parcial/no aplicable, compatibilidad legada, marcado de estado y rechazo de taxonomía desconocida.
- **Infraestructura:** payload con tenant/estado, selección filtrada, promoción rechazada entre tenants y deduplicación por hash sin reutilización cruzada.
- **Aplicación:** ingesta base diferida sin llamadas VLM, flujo diferido reentrante con re-indexación selectiva y reanudación, QA textual con cero llamadas a visión y propagación de cobertura, además de Zero-Log por tenant.
- **Compuertas:** `ruff check`, `ruff format --check`, `mypy`, `pytest` con cobertura >= 80 % y `just gate`; `maas sync`/`check` con ciclos intencionales.

## 8. No-goals

- Sin cambios al perfil validado de razonamiento, contexto o muestreo del modelo de consulta.
- Sin invocaciones automáticas de visión en el turno estándar de QA.
- Sin rediseño de la persistencia jerárquica de P3.A.

## 9. Evidencia de cierre y compuertas

| Compuerta | Resultado |
|---|---|
| `uv run --no-sync ruff check .` | ✅ `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ `137 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ `Success: no issues found in 67 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ `366 passed, 6 warnings`, cobertura **85.96% >= 80%** |
| `just gate` | ✅ `Gate estructural completo en verde.` |
| `maas sync .ai-wiki` / `maas check` | ✅ 14 nodos sincronizados; 0 colgantes y 0 aislados (ciclos intencionales) |

Pruebas P3.B: `tests/unit/domain/test_visual_coverage.py` (estados cerrados, compatibilidad legada, cobertura completa/parcial/no aplicable y anotación), `tests/unit/infrastructure/test_qdrant_visual_ledger.py` (payload con tenant/estado, selección filtrada, promoción rechazada entre tenants, deduplicación por hash consciente de tenant) y `tests/unit/application/test_ingest_manual_p3b.py` + `tests/unit/application/test_orchestrate_agent_p3b.py` (ingesta base diferida sin VLM, re-indexación selectiva, promoción, reparación sin VLM, degradación reanudable, aislamiento por tenant, QA textual con cobertura parcial y cero llamadas a visión, Zero-Log). Dobles deterministas, sin Qdrant ni LM Studio reales.

## 10. Hallazgos y decisiones de implementación

- El acoplamiento real estaba en `_enrich_visual_chunks` dentro de la ventana de ingesta: el modo diferido es opt-in (`ingest_deferred_visual_enrichment_enabled=False` conserva la ruta inline) y, cuando está activo, omite VLM, preflight de visión y el guardia serial de workers.
- El libro de madurez P3.A se extendió con `deferred`: una unidad visual puede persistirse como metadato base sin transcripción consolidada, manteniendo la cuadratura (`persisted = enriched + reused + plain + deferred`).
- El carril diferido usa una corrida de manifiesto estable por tenant (sin depender del conjunto cambiante de pendientes) y el plan de reanudación P3.A para omitir o reparar unidades ya comprometidas.
- El estado visual vive en el payload del vector store junto con `tenant_id`; la promoción se rechaza si los puntos no pertenecen al tenant. La deduplicación por hash acepta puntos legados sin tenant y excluye los de otro tenant.
- La cobertura parcial se propaga al prompt como marcador cerrado y al DTO de respuesta; el camino estándar `buscar_manual` no invoca visión. La herramienta explícita `analizar_imagen` (imagen subida o intención visual) queda fuera del alcance "estándar" y conserva su comportamiento validado.
