# SAD-16 · Entregas A.1, B.1 y Adenda D: integridad de cierre, cuarentena y retención en ingesta

Nodo de la orden de estabilización (especificación en Entrega A, implementación TDD en Entrega B, rama `feat/phase4-stabilization-impl` desde `develop` @ `61b8c50`). Adenda D (solo especificación, sin código/pruebas/config): cierre de brechas observadas en ingesta de alta densidad, proyección de catálogo/UI y desacoplamiento de evidencia base frente a degradaciones visuales. Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3a-persistence]] (SAD-12), [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13), [[.ai-wiki/spec-phase3-p3c-contention]] (SAD-14) y [[.ai-wiki/00-spec-matrix]]. Rama `docs/phase4-stabilization-spec` desde `develop` @ `95a28b1` (reverso de P3.D mergeado, PR #65; SAD-15 marcada **Revertida**).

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

- **INV-A4 (sin falso positivo de éxito / proyección de catálogo):** la respuesta de ingesta, el resumen agregado, la telemetría durable y la proyección de catálogo/UI solo pueden declarar `success`/`completed`/`cargado` cuando `completion_state=committed`, la verificación de integridad es `ok`, `accounting=square` y existe evidencia durable de compromiso efectivo (`sub_batches_committed > 0` y `chunks`/unidades comprometidas > 0 para ejecuciones con material indexable). Una ejecución con `windows_committed=0`, `sub_batches_committed=0`, `embed_s=0.000`, `upsert_s=0.000` y/o `chunks=0` **nunca** se proyecta como éxito: se expone el estado terminal durable real (`quarantined|partial|aborted`) con motivo cerrado y contadores agregados. La UI/capa de presentación consume exclusivamente ese estado terminal durable/DTO; la ausencia de excepciones no controladas no constituye señal de éxito.
- **INV-A5 (desacoplamiento de evidencia base y escala síncrona):** la consolidación durable de la evidencia textual/base de un documento no puede quedar bloqueada por degradaciones puntuales de enriquecimiento visual (`vlm_output_unparseable`, `vlm_unavailable`, timeouts o cuarentenas visuales). El blast radius de una degradación visual se limita al ítem/ventana/sub-lote visual afectado; los chunks base válidos y sus embeddings/upserts siguen una ruta de compromiso independiente y auditable. En modo síncrono de alta densidad, las fronteras de ventana/sub-lote deben ofrecer oportunidades de compromiso incremental de la evidencia base; el agotamiento/acumulación de degradaciones visuales puede cerrar la ejecución como `partial` o `quarantined` para la cobertura visual, pero solo si el manifiesto distingue con cuadratura qué unidades base quedaron comprometidas y cuáles visuales quedaron pendientes/cuarentenadas. Nunca se promociona cobertura visual no comprometida ni se oculta la pérdida de compromiso base.

## 3. Contrato de retención de activos derivados

- **Regla de retención:** la limpieza de artefactos derivados está **condicionada al estado de compromiso real** de la ejecución. Solo se autoriza cuando `completion_state=committed`, la verificación de integridad es `ok` y no existe ninguna ventana abierta, parcial o cuarentenada para ese tenant y esa generación.
- **Prohibición de purga silenciosa:** en estados `partial`, `quarantined` o `aborted`, la limpieza de derivados queda bloqueada. Si se omite por política de retención, debe emitirse un contador agregado (`artifacts_retained`, con motivo cerrado) sin exponer rutas, nombres de archivo ni hashes.
- **Retención ante no-compromiso observable:** si el cierre durable no confirma unidades comprometidas (por ejemplo `windows_committed=0`, `sub_batches_committed=0`, `chunks=0`) o el estado terminal es `quarantined`/`partial`/`aborted`, todos los derivados y registros permanecen retenidos para auditoría/reentrada; la ausencia de vectores en el almacén no autoriza purga ni proyección de éxito.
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

## 11. Adenda D (brecha funcional observada: alta densidad síncrona, catálogo/UI y desacoplamiento base-visual)

Rama de especificación `docs/phase4-d-ingest-router-spec-gaps` desde `develop` @ `77fcecf` (PR #68 mergeado). Cierra brechas observadas en validación funcional real sin cambios de código/pruebas/configuración en este ciclo.

### 11.1 Evidencia operativa (sin supuestos)

| Escenario | Modo | Resultado observado | Lectura contractual |
|---|---|---|---|
| 2 PDFs moderados (~2,5 MB y ~2,2 MB, ~30 páginas c/u) | Síncrono, secuencial | Ingesta exitosa; vectores comprometidos; documentos visibles tras recargar UI; consultas respondidas con datos correctos | Compromiso durable y proyección de catálogo coherentes |
| 1 PDF alta densidad (~4 MB, ~90 páginas, `run_id=244a00b4ddf5`) | Síncrono, secuencial | Sin excepción no controlada; `artifacts_retained=366`, `retention_state=retained_quarantine`; manifiesto `quarantined`; `windows_committed=0`, `sub_batches_committed=0`, `embed_s=0.000`, `upsert_s=0.000`, `chunks=0`; ~48,9 min; degradaciones puntuales `vlm_output_unparseable`, `vlm_unavailable` | **No-compromiso**: no puede proyectarse como éxito ni ocultar la ausencia de compromiso durable |

Contraste: el mismo modo síncrono consolida en volumen moderado; el fallo de alta densidad evidencia efecto de escala/acumulación de degradaciones y aislamiento de ventana que bloqueó el compromiso de evidencia textual/base.

### 11.2 Contrato de proyección de estado (UI/catálogo/API)

- La UI, el catálogo de fuentes y cualquier DTO/resumen de ingesta deben proyectar **solo** el estado terminal durable del manifiesto (`committed|partial|quarantined|aborted`) y sus contadores de compromiso.
- `success`/documento "cargado"/visible en catálogo requiere `completion_state=committed` + integridad `ok` + cuadratura `square` + unidades comprometidas > 0. Cualquier otro caso se proyecta como no exitoso con estado cerrado y motivo agregado; el documento no aparece como cargado.
- Prohibido inferir éxito por: ausencia de excepción no controlada, existencia de derivados en disco, extracción/figuras detectadas, o finalización del hilo/progreso.
- La capa de presentación no captura excepciones para fabricar éxito; consume el resultado tipado del caso de uso y el estado durable. Esto preserva la frontera hexagonal: la decisión es de dominio/aplicación, la presentación solo renderiza.

### 11.3 Desacoplamiento base vs. visual (contrato objetivo)

| Plano | Unidad | Regla de compromiso | Efecto de degradación visual |
|---|---|---|---|
| Evidencia base/textual | Chunk textual/base indexable y su vector | Comprometible de forma independiente cuando extracción, embedding y upsert base son válidos; se registra en manifiesto con madurez/estado propio | No se bloquea por fallos VLM de otros ítems; conserva trazabilidad de `chunks`/`sub_batches_committed` base |
| Enriquecimiento visual | Ítem visual asociado a chunk/activo | Comprometible solo con resultado visual válido o degradación trazable según política; puede quedar `pending|degraded|quarantined` | Aísla solo el ítem/ventana visual; no invalida chunks base ya comprometidos |
| Catálogo/documento | Agregado de ejecución | Visible como "cargado" solo si hay compromiso base durable; la cobertura visual puede ser `partial/deferred/quarantined` | La UI debe mostrar cobertura visual parcial, no éxito total ni desaparición silenciosa |

**Trade-offs explícitos:**
- *Consistencia vs. disponibilidad de evidencia:* se prioriza comprometer evidencia base verificable antes que completar enriquecimiento visual; el costo es cobertura visual parcial diferida/cuarentenada.
- *Atomicidad por ventana vs. progreso:* ventanas/sub-lotes más pequeños aumentan oportunidades de compromiso y reanudación, pero incrementan metadatos/manifiesto; el límite se gobierna por configuración existente de ventana/sub-lote y presupuestos de memoria/cola.
- *Síncrono alta densidad:* en modo síncrono no se permite que la ruta visual degrade el compromiso base; si el presupuesto visual se agota o se acumulan degradaciones, el carril visual se difiere/cuarentena y el cierre base se evalúa por evidencia base comprometida. El estado final puede ser `partial` (base comprometida, visual incompleto) o `quarantined` (sin base comprometida verificable), pero nunca `committed` falso.
- *Retención:* cualquier estado no `committed` conserva derivados/manifiesto para auditoría y reentrada (INV-A2/A4).

### 11.4 Condiciones de escalamiento (modo síncrono, alta densidad)

Antes de declarar cierre en documentos de alta densidad (muchas páginas/figuras/ventanas), la ejecución debe cumplir:
1. **Compromiso incremental acotado:** cada sub-lote base confirmado persiste manifiesto + contadores antes de continuar con la siguiente ventana visual.
2. **Aislamiento por ventana:** una ventana visual degradada/cuarentenada no revierte sub-lotes base ya comprometidos ni impide evaluar ventanas siguientes para base.
3. **Presupuesto explícito:** el tiempo/cooldown/cola visual acotado no consume el presupuesto de compromiso base; al agotarse, el resultado visual queda diferido/cuarentenado con razón cerrada.
4. **Criterio de no-éxito:** `sub_batches_committed==0` o ausencia de unidades base comprometidas => estado no exitoso, aunque existan derivados extraídos.
5. **Reentrada:** `plan_resume` retoma solo lo no comprometido; no reprocesa base ya comprometida ni borra derivados retenidos.

### 11.5 Anclas previstas para la remediación (próxima iteración TDD, fuera de este ciclo)

| Capa | Ancla prevista | Responsabilidad |
|---|---|---|
| Dominio | `src/domain/services/ingest_completion.py`, `src/domain/services/hierarchical_persistence.py` | INV-A4/A5, distinción base vs visual, criterio de éxito por compromiso efectivo |
| Aplicación | `src/application/use_cases/ingest_manual.py`, `src/application/dtos/ingestion_dtos.py` | Proyección de estado terminal durable, no éxito con cero comprometidos, desacoplamiento de commit base/visual |
| Presentación | `src/presentation/web_app.py` | Renderizar solo estado durable/DTO; nunca éxito por ausencia de excepción |
| Pruebas (TDD futuro) | `tests/unit/application/test_ingest_manual_*.py`, `tests/unit/domain/test_ingest_completion.py` | Cero comprometidos => no éxito; visual degradado no bloquea base; alta densidad con cuarentena visual parcial |

### 11.6 Criterios de aceptación (verificación futura)

- Reproducir el escenario de alta densidad: si `sub_batches_committed==0`/`chunks==0`, UI y DTO exponen `quarantined|partial|aborted`, nunca `success`.
- Con degradaciones visuales puntuales (`vlm_output_unparseable`/`vlm_unavailable`), los chunks base válidos quedan comprometidos y visibles en catálogo; la cobertura visual queda parcial/cuarentenada con contadores.
- `artifacts_retained` y manifiesto permiten auditar la corrida sin rutas/hashes/contenido.
- `just gate` verde y suite TDD cubre los invariantes INV-A4/A5.

[[.ai-wiki/00-spec-matrix]]

## 12. Cierre de la Adenda D (implementación y verificación)

Rama de remediación `feat/phase4-d-addendum-impl` desde `develop` @ `02f3b86` (Adenda D spec-only mergeada, PR #69, commit `3be352e`). Ciclo TDD Red→Green→Refactor sobre la batería RED registrada antes del código.

**INV-A4 materializada (proyección ligada a compromiso durable):** `decide_projection` (dominio puro) solo devuelve `loaded` cuando `completion_state=committed`, `integrity=ok`, `accounting=square`, `sub_batches_committed>0` y unidades persistidas > 0; cualquier otro caso expone `not_loaded` con motivo cerrado (`partial|quarantined|integrity_mismatch|accounting_mismatch|no_committed_units`). `IngestionResultDTO` se amplía de forma aditiva (`completion_state`, `projection_state`, `reason_code`, `retention_state`, `sub_batches_committed`, `visual_degraded`, `visual_coverage`, `accounting`, `run_id`); `failed_files` transporta únicamente el código cerrado `controlled_exception`. `web_app.run_ingestion` renderiza exclusivamente el estado terminal durable del DTO (`Estado terminal/Proyeccion/Exito/Motivo/Retencion/Cobertura visual`) y nunca infiere éxito por ausencia de excepción; con DTO legacy sin campos durables degrada a `unknown`/`not_loaded`.

**INV-A5 materializada (aislamiento base vs. visual):** `decide_base_visual_commit` (dominio puro) descompone cada ventana en unidades base comprometibles y visuales degradados retenidos; `ingest_manual` compromete incrementalmente la base (`_commit_window` atómico por sub-lote, `sub_batches_committed` contado), retiene los ítems visuales degradados con contadores (`visual_degraded`, `visual_coverage=partial|quarantined`) y cierra como `partial` (o `quarantined` si no queda base comprometible). Una ventana 100% visual degradada se cuarentena sin revertir sub-lotes base ya comprometidos (§11.4). La cuadratura se verifica contra los registros `committed` del manifiesto (`accounting=square|mismatch`).

| Capa | Ancla real | Responsabilidad |
|---|---|---|
| Dominio | `src/domain/services/ingest_completion.py` | `decide_projection`, `decide_base_visual_commit`, `PROJECTION_LOADED/NOT_LOADED`, `ACCOUNTING_*`, `VISUAL_COVERAGE_*`, `CompletionEvidence.sub_batches_committed` |
| Aplicación | `src/application/use_cases/ingest_manual.py`, `src/application/dtos/ingestion_dtos.py` | Commit base incremental aislado de degradaciones visuales, cierre `partial` honesto, retención, DTO aditivo Zero-Log |
| Presentación | `src/presentation/web_app.py` | Render del estado terminal durable; sin impresión de `failed_files` opacos ni éxito inferido |
| Pruebas | `tests/unit/domain/test_ingest_completion_addendum_d.py`, `tests/unit/application/test_ingest_manual_addendum_d.py`, `tests/unit/presentation/test_web_app_addendum_d.py` (+ ajustes legacy `test_ingest_completion.py`, `test_ingest_manual_p2.py`, `test_ingest_manual_sad16.py`) | Cero comprometidos ⇒ no éxito; base compromete con visual degradado; UI consume estados terminales; Zero-Log sin nombres/rutas |

**Validación funcional secuencial controlada (alta densidad real vs. moderado; LM Studio inalcanzable en la estación ⇒ degradaciones VLM deterministas `vlm_output_unparseable`/`vlm_unavailable` con extractor PyMuPDF real, manifiesto durable real y embedding/local-store deterministas):**
- **Alta densidad (~4 MB/~90 págs., identidad determinista `run_id=244a00b4ddf5`, la misma corrida de la brecha):** 492 chunks extraídos, **489 chunks base comprometidos en 2 sub-lotes** (Gap 1: 0 comprometidos con éxito reportado), 3 visuales degradados aislados, `completion_state=partial`, `projection_state=not_loaded`, `reason_code=partial`, `retention_state=retained_uncommitted`, `accounting=square`, `integrity=ok`, manifiesto left-open auditable, 549 derivados retenidos en disco. **Sin éxito falso.**
- **Moderado (~2,5 MB/~30 págs.) con enriquecimiento sano:** `committed`/`loaded`/`reason=none`, `cleaned_committed`, 95 chunks, manifiesto `completed`, catálogo tras recarga con 1 fuente y 95 puntos = chunks comprometidos.
- **Variante de cero comprometidos (identidad nueva, VLM `vlm_unavailable` sostenido):** fail-fast del lote controlado tras publicar el estado durable honesto (`completion_state=aborted`, `retention_state=retained_uncommitted`, `sub_batches_committed=0`, `artifacts_retained=142`, manifiesto left-open), 213 derivados retenidos en disco, catálogo sin la fuente, mensaje controlado sin rutas. El DTO/UI nunca recibe éxito.
- **Auditoría Zero-Log sobre 318 registros:** 0 violaciones (sin nombres de documento, rutas del host, ni contenido). Hallazgo preexistente documentado fuera de la adenda: `qdrant_adapter` emite una vez la ruta del almacén local.

Compuertas: `ruff` ✅ · `format` ✅ (172 archivos) · `mypy` ✅ (79 fuentes) · `pytest` ✅ 515/515 (87.62%) · `just gate` ✅.

[[.ai-wiki/00-spec-matrix]]
