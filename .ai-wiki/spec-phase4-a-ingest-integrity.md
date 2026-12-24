# SAD-16 · Entregas A.1 y B.1: integridad de cierre, cuarentena y retención en ingesta

Nodo de la orden de estabilización (especificación en Entrega A, implementación TDD en Entrega B, rama `feat/phase4-stabilization-impl` desde `develop` @ `61b8c50`). Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3a-persistence]] (SAD-12), [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13), [[.ai-wiki/spec-phase3-p3c-contention]] (SAD-14) y [[.ai-wiki/00-spec-matrix]]. Rama `docs/phase4-stabilization-spec` desde `develop` @ `95a28b1` (reverso de P3.D mergeado, PR #65; SAD-15 marcada **Revertida**).

## 1. Objetivo y diagnóstico sobre la línea base vigente

Tras el reverso controlado de P3.D, la ingesta conserva la persistencia jerárquica de P3.A, pero existen tres brechas de integridad que pueden dar lugar a cierres aparentes y purgas silenciosas:

1. **Cierre declarado sin compromiso durable efectivo:** el resumen agregado de telemetría puede publicarse con `action=completed` aunque existan sub-lotes fallidos o ventanas cuarentenadas; en ese caso el manifiesto permanece abierto (`left_open`) y no se emite `close_run` con estado terminal. El estado observable de la ejecución y el estado durable del manifiesto pueden divergir.
2. **Retención no gobernada por el compromiso real:** la limpieza de derivados solo excluye los fragmentos confirmados en memoria y se ejecuta sobre la lista de ventanas cuarentenadas, sin consultar el estado del manifiesto ni la integridad verificada. Si un derivado pertenece a una ventana cuarentenada, abierta o parcial y no figura en la protección en memoria, puede eliminarse del disco sin dejar rastro auditable, comprometiendo la reanudación y la inspección posterior.
3. **Trazabilidad de reentrada incompleta ante purgas:** la identidad determinista de ejecución y el registro de reintentos (`retry_of`) preservan generaciones previas en el manifiesto, pero la retención de artefactos no distingue generaciones ni estados de compromiso, por lo que una reentrada puede encontrar derivados ausentes y no ser capaz de auditar la generación anterior.

## 2. Contrato de completitud y estados de cierre

Se define una **taxonomía cerrada de cierre de ejecución**, derivada exclusivamente del estado durable del manifiesto y de la integridad verificada, nunca de la ausencia de excepciones:

| Estado de cierre | Condición necesaria y suficiente | Reentrancia permitida |
|---|---|---|
| `committed` | Manifiesto cerrado con estado duradero confirmado (`completed`), verificación de integridad `ok`, `accounting=square`, sin ventanas abiertas/parciales/cuarentenadas ni unidades no comprometidas | No requerida; auditoría consultable |
| `partial` | Existen unidades no comprometidas o ventanas abiertas/parciales, sin cuarentena ni aborto; manifiesto no cerrado como completado | Sí, `plan_resume` retoma solo unidades no comprometidas del tenant |
| `quarantined` | Existe al menos una ventana o registro en cuarentena o un informe de integridad distinto de `ok` | Sí, de forma aislada: nunca se reutilizan ni promueven unidades cuarentenadas |
| `aborted` | Corte temprano del lote o fallo de preflight con persistencia parcial nula o acotada | Sí, con la misma identidad de ejecución si el contenido y las versiones no cambiaron |

**Invariantes:**
- **INV-A1 (completitud):** ninguna ejecución puede declararse completada sin compromiso durable efectivo; el estado publicado en el resumen agregado, el estado de la respuesta de ingesta y el estado del manifiesto deben coincidir. Si el cierre duradero falla, la ejecución degrada a `partial` o `quarantined` según corresponda y nunca a `committed`.
- **INV-A2 (cuarentena coherente):** una ventana cuarentenada no puede reindexarse ni promoverse como evidencia consolidada; su existencia fuerza estado de ejecución `quarantined` y bloquea la limpieza de derivados.
- **INV-A3 (cuadratura):** el número de unidades confirmadas, fallidas, cuarentenadas y reanudadas debe cuadrar con los registros del manifiesto (`accounting=square`); cualquier descuadre se reporta como degradación de integridad, no como cierre exitoso.

## 3. Contrato de retención de activos derivados

- **Regla de retención:** la limpieza de artefactos derivados está **condicionada al estado de compromiso real** de la ejecución. Solo se autoriza cuando `completion_state=committed`, la verificación de integridad es `ok` y no existe ninguna ventana abierta, parcial o cuarentenada para ese tenant y esa generación.
- **Prohibición de purga silenciosa:** en estados `partial`, `quarantined` o `aborted`, la limpieza de derivados queda bloqueada. Si se omite por política de retención, debe emitirse un contador agregado (`artifacts_retained`, con motivo cerrado) sin exponer rutas, nombres de archivo ni hashes.
- **Alcance acotado:** toda purga autorizada se limita a derivados ubicados estrictamente dentro del directorio de imágenes derivadas configurado, nunca a originales, nunca mediante enlaces simbólicos y nunca fuera del particionamiento del tenant. La protección se resuelve contra registros comprometidos del manifiesto, no solo contra listas en memoria.
- **Fallos de limpieza:** un error de borrado no invalida el compromiso durable, pero se contabiliza de forma agregada y no puede interpretarse como pérdida de evidencia confirmada.

## 4. Trazabilidad de reentrada y generaciones

- La identidad de ejecución permanece **determinista y opaca** a partir de tenant, contenido de origen y versiones de política/transformación; dos ejecuciones con la misma identidad reanudan la misma generación, sin colisionar con generaciones previas de contenido o política distintos.
- Los registros de reintento (`retry_of`) y los eventos duraderos conservan el historial de la generación: superseden la decisión, nunca borran el registro anterior ni los derivados retenidos de ventanas no comprometidas.
- `plan_resume` se limita a ventanas no comprometidas y unidades no confirmadas del tenant; las unidades comprometidas no se re-enriquecen ni se re-indexan.
- La auditoría de ejecuciones parciales debe poder responder, sin leer contenido documental, cuántas ventanas quedaron abiertas, parciales o cuarentenadas, cuántas unidades se reanudaron y si la retención se aplicó o se bloqueó.

## 5. Fronteras hexagonales e ISP

- La decisión de cierre, retención y reanudación pertenece al dominio puro; el caso de uso de ingesta orquesta y publica el resultado; el almacén de manifiesto y el planificador de limpieza permanecen detrás de sus puertos segregados existentes (`IManifestLifecycle`, `ICheckpointRegistry`, `IManifestIntegrityVerifier`), sin ampliar sus responsabilidades con lógica de borrado ni de transporte.
- El caso de uso no debe consultar rutas del host ni construir planes de borrado directamente: consume una decisión cerrada de retención basada en el estado del manifiesto.

## 6. Observabilidad Zero-Log y multi-inquilino

- Contadores agregados por estado de cierre (`committed|partial|quarantined|aborted`), motivo de retención (`retained_uncommitted|retained_quarantine|cleaned_committed|cleanup_failed`), ventanas por estado, unidades reanudadas y resultado de integridad.
- **Prohibido** registrar rutas del host, hashes crudos, *prompts*, *payloads*, nombres de documentos ni contenido documental; tampoco mezclar contadores entre tenants ni permitir que un tenant planifique limpieza sobre artefactos de otro.

## 7. Anclas de la especificación (Entrega A)

| Capa | Ancla prevista | Responsabilidad prevista |
|---|---|---|
| Dominio | `src/domain/services/hierarchical_persistence.py`, `src/domain/services/visual_enrichment_identity.py` | Estado de cierre, verificación de integridad, decisión de retención condicionada al compromiso y plan de reanudación por generación |
| Dominio | `src/domain/ports/ingestion_manifest.py` | Puertos segregados de ciclo de vida, checkpoint e integridad (sin cambios de contrato previstos) |
| Aplicación | `src/application/use_cases/ingest_manual.py` | Coherencia resumen↔manifiesto, bloqueo de limpieza en estados no comprometidos y publicación agregada |
| Aplicación | `src/domain/services/visual_enrichment_telemetry.py` | Taxonomía cerrada de cierre/retención en el resumen Zero-Log |
| Infraestructura | `src/infrastructure/persistence/ingestion_manifest.py` | Persistencia atómica por tenant/generación y lectura del estado durable para la decisión de retención |

## 8. Estrategia de verificación (Entrega B, TDD)

- Regresión: `committed` solo con cierre duradero e integridad `ok`; `partial`/`quarantined`/`aborted` nunca publican `completed`.
- Retención: purga autorizada solo en `committed`; bloqueo explícito con ventanas cuarentenadas, abiertas o parciales; sin borrado de originales ni cruces de tenant.
- Reentrada: misma identidad reanuda sin colisionar con generaciones previas; unidades comprometidas no se re-enriquecen; historial `retry_of` consultable.
- Zero-Log: ausencia de rutas, hashes crudos, payloads y contenido en resúmenes y eventos.

## 9. Trade-offs y límites

- Bloquear la limpieza mientras exista cualquier ventana no comprometida conserva artefactos para auditoría a costa de ocupación temporal de disco; el presupuesto de almacenamiento local debe monitorizarse, sin purgas automáticas destructivas.
- La retención no repara un manifiesto corrupto: obliga a cuarentena y a intervención deliberada, en lugar de inferir compromisos.

## 10. Cierre de la Entrega B (implementación y verificación)

**Política pura materializada:** `src/domain/services/ingest_completion.py` decide `completion_state` (`committed|partial|quarantined|aborted`), `retention_state` (`cleaned_committed|retained_uncommitted|retained_quarantine|cleanup_failed`), `windows_open` y `artifacts_retained` a partir del compromiso durable, la verificación de integridad y la cuadratura del manifiesto. `VISUAL_ENRICHMENT_SUMMARY` mantiene `action=completed` solo si `completion_state=committed`; la cuarentena tiene precedencia sobre `aborted` y ambas retienen derivados. La limpieza se autoriza únicamente en `committed` y protege los chunk IDs confirmados del manifiesto (`_protected_chunks`), no solo los de memoria.

**Corrección de integridad:** `verify_manifest` valida `retry_of` contra los índices históricos de la ventana, no únicamente contra los registros activos, preservando la trazabilidad de reentrada por generación (§4).

**Zero-Log (§6):** `INGEST_EXTRACT`, `INGEST_SKIP` y `INGEST_ERROR` dejaron de emitir `source=<nombre de archivo>` y ahora publican `source=opaque`; se añadió una prueba TDD dedicada que verifica ausencia de nombres de documento, rutas y hashes crudos en los eventos de ingesta.

| Capa | Ancla real | Responsabilidad |
|---|---|---|
| Dominio | `src/domain/services/ingest_completion.py`, `src/domain/services/hierarchical_persistence.py`, `src/domain/services/visual_enrichment_telemetry.py` | Decisión pura de cierre/retención, verificación histórica de `retry_of` y taxonomía cerrada del resumen |
| Aplicación | `src/application/use_cases/ingest_manual.py`, `src/application/dtos/ingestion_dtos.py` | Coherencia resumen↔manifiesto, bloqueo de purga en ventanas abiertas/parciales/cuarentenadas y eventos `source=opaque` |
| Pruebas | `tests/unit/application/test_ingest_manual_sad16.py`, `tests/unit/domain/test_hierarchical_persistence.py`, `tests/unit/domain/test_visual_enrichment_telemetry.py` | Cierre committed vs abortado/cuarentenado, retención, `retry_of` histórico y Zero-Log |

**Verificación funcional (validación secuencial acotada sobre los 2 PDFs de `data/smoke_test`, páginas ≤2, sin inferencia VLM/LLM real ni reingestas masivas):**
- `committed`: 2 documentos, 12 chunks, `action=completed`, `completion_state=committed`, `retention_state=cleaned_committed`, `durable_terminal_state=completed`, 7 derivados visuales reales.
- `aborted` (fallo VLM simulado tras la primera inferencia): `action=aborted`, `completion_state=aborted`, `retention_state=retained_uncommitted`, `artifacts_retained=10`, centinela de derivado preservado.
- Auditoría Zero-Log sobre 71 registros: `forbidden_hits=[]`, `raw_sha256_hits=0`.

Compuertas: `ruff` ✅ · `format` ✅ (160 archivos) · `mypy` ✅ (75 fuentes) · `pytest` ✅ (454/454, 87.01%) · `just gate` ✅.

[[.ai-wiki/00-spec-matrix]]
