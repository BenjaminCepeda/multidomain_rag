# SAD-12 · Fase P3.A: persistencia jerárquica y reentrante de la ingesta

Nodo de la orden P3.A. Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-architecture-target]] §5.3/§5.7, [[.ai-wiki/spec-testing-quality]] y [[.ai-wiki/00-spec-matrix]]. Rama `feat/phase3-p3a-hierarchical-persistence` desde `develop` @ `6205cd3` (P2.1 mergeado, PR #60).

## 1. Objetivo y diagnóstico

P2 consolidó ventanas completas con checkpoints inmutables, pero el progreso persistido no sobrevive a un corte del proceso: el `run_id` es aleatorio por ejecución, el manifiesto solo existe en memoria y `_commit_window` persiste el micro-lote sin registrar su estado durable. Un fallo de un micro-lote deja un checkpoint parcial sin marcador y una interrupción obliga a re-extraer y re-enriquecer todo. `processed_files_path` existe en `Settings` pero no se usa.

P3.A introduce un modelo jerárquico de persistencia (ejecución → ventana → sub-lote → unidad) con identidad determinista por contenido, registro durable de estados, reanudación determinista y cuarentena explícita, sin cambiar el carril de consulta ni la exclusión mutua del carril visual.

## 2. Invariantes de dominio

- **Identidad de contenido:** `run_id` = UUID5 determinista sobre tenant, hashes de contenido ordenados y versiones de política/transformación; `source_digest` opaco en la cabecera detecta colisiones. Los identificadores se validan contra un alfabeto seguro antes de cualquier ruta.
- **Jerarquía:** cabecera de ejecución (`tenant_id`, `run_id`, `source_digest`, versiones, estado terminal) → registros de sub-lote (`window_index`, `attempt`, `sub_batch_index`) → unidades (`chunk_ids`). Una ventana agrega sus registros del intento máximo; un intento nuevo reemplaza lógicamente al anterior sin borrar su auditoría.
- **Madurez visual (taxonomía cerrada):** `plain | enriched | reused | degraded | pending`. El libro de madurez de cada sub-lote debe sumar exactamente las unidades solicitadas.
- **Compromiso (taxonomía cerrada):** `staged | committed | failed | quarantined`. Solo `committed` es reanudable.
- **Cuarentena (taxonomía cerrada):** `open | committed | partial | quarantined`. Una ventana con algún registro no cuadrado entra en cuarentena; una ventana con algún registro fallido queda `partial` (sus sub-lotes comprometidos sí son reanudables).
- **Contabilidad cuadrática por unidad persistida:** solicitadas = persistidas + en cuarentena + pendientes/fallidas; persistidas = enriquecidas + reutilizadas; en cuarentena = degradadas. Un registro es cuadrado solo si su libro de madurez suma las solicitadas y las igualdades anteriores se cumplen. La suma de sub-lotes de una ventana debe cuadrar con los totales de la ventana y con la ejecución.
- **Integridad:** digests por registro, unicidad global de unidad comprometida, coherencia tenant/ejecución, índices sin duplicados y ausencia de huecos en cada intento. Razones cerradas: `accounting_mismatch`, `identity_mismatch`, `tenant_mismatch`, `digest_mismatch`, `duplicate_unit`, `corrupt_record`.
- **Cuarentena aislada:** un descuadre o corrupción en un registro/ventana se marca y no se reutiliza; el resto de ventanas y el documento continúan. Una cabecera corrupta aísla la ejecución completa y obliga a una nueva generación segura, nunca a reutilizar estado dudoso.

## 3. Puertos segregados (ISP)

| Puerto | Operaciones | Consumidor |
|---|---|---|
| `IManifestLifecycle` | `load`, `save_header`, `close_run` | Ingesta |
| `ICheckpointRegistry` | `register`, `last_committed` | Ingesta y reanudación |
| `IIntegrityVerifier` | `verify` | Reanudación (planificación) |

La consulta no depende de ninguno. La enriquecimiento visual consume solo el plan de reanudación derivado (conjunto de unidades comprometidas), no la escritura del manifiesto.

## 4. Capas y componentes

| Módulo | Responsabilidad | Spec anchor |
|---|---|---|
| `src/domain/services/hierarchical_persistence.py` | Invariantes puras: identidades, libro de madurez, registro de sub-lote, ventana, cabecera, manifiesto, plan de reanudación, informe de integridad y digest de contenido. Sin transporte, archivos, MaaS ni infraestructura | [[.ai-wiki/spec-contracts-schemas]] · [[.ai-wiki/spec-multimodal-flows]] |
| `src/domain/ports/ingestion_manifest.py` | Interfaces segregadas de ciclo de vida, registro de checkpoints y verificación de integridad | [[.ai-wiki/spec-contracts-schemas]] |
| `src/application/use_cases/ingest_manual.py` | Identidad determinista por contenido; carga/verificación del manifiesto; filtrado de unidades ya comprometidas antes de enriquecer; persistencia atómica por sub-lote; cuarentena/parcial por ventana; métricas separadas de extracción base, enriquecimiento, re-indexación y checkpoint; formato normalizado de resúmenes | [[.ai-wiki/spec-multimodal-flows]] · [[.ai-wiki/spec-contracts-schemas]] |
| `src/infrastructure/persistence/ingestion_manifest.py` | Almacén de archivos por tenant: cabecera atómica (`tmp` + `fsync` + `os.replace` + `fsync` de directorio), registro de eventos con `O_APPEND` + `fsync`, relectura tolerante a cola parcial de caída, validación de rutas seguras, cuarentena y cierre terminal. Sin rutas ni hashes en logs | [[.ai-wiki/spec-local-environment]] · [[.ai-wiki/spec-architecture-target]] §5.3/§5.7 |
| `src/infrastructure/composition/root.py` | Cableado del almacén de archivos, registro de checkpoints y verificador de integridad | [[.ai-wiki/spec-architecture-target]] |

## 5. Resiliencia y reanudación

- Cada sub-lote es la frontera atómica: embeddings → upsert idempotente por `chunk_id` → registro durable. Si el proceso cae entre upsert y registro, la reanudación repite el upsert (idempotente) sin duplicar unidades.
- Al reanudar, se extraen los documentos, se descartan las unidades ya comprometidas y solo se enriquecen las pendientes; las ventanas en cuarentena se reprocesan con intento nuevo.
- Un fallo de persistencia se acota al sub-lote: la ventana queda parcial, el resto de ventanas y documentos continúa. El resumen único publica sub-lotes comprometidos/fallidos/en cuarentena.
- Presupuestos de pausa agotados no pierden progreso: lo comprometido permanece y lo pendiente se reanuda.
- Serialización VLM y exclusión mutua de modelos pesados intactas (1 worker efectivo, semáforo 1).

## 6. Zero-Log y aislamiento

- Logs solo con claves numéricas/booleanas y taxonomías cerradas; sin rutas, hashes crudos, prompts, payloads ni contenido documental. Se retiran los prefijos de hash de los logs de omisión por duplicado.
- Partición estricta por `tenant_id` en rutas y validación; un registro con tenant o ejecución ajenos se rechaza. Sin reutilización cruzada de estados no consolidados.

## 7. Estrategia TDD y evidencia

- **Dominio:** cuadratura por sub-lote, transiciones de compromiso/cuarentena, plan de reanudación por ventana e intento, detección de duplicados/descuadres/digest/tenant.
- **Infraestructura:** escritura atómica e idempotente, cola parcial de caída ignorada, corrupción interior detectada, aislamiento entre tenants, ausencia de datos sensibles en logs.
- **Aplicación:** corte simulado con reanudación sin re-enriquecer lo comprometido, fallo acotado de sub-lote sin abortar el documento, cuarentena aislada y no reutilización entre tenants. Dobles deterministas, sin Qdrant/LM Studio reales.
- **Compuertas:** `ruff check`, `ruff format --check`, `mypy`, `pytest` con cobertura >= 80 % y `just gate`; `maas sync`/`check` con ciclos intencionales.

## 8. No-goals

- Sin cambios en el perfil de calidad de consulta ni invocaciones de visión en el turno estándar de preguntas y respuestas.
- Sin rediseño de ventanas, caché durable ni desacoplamiento base de P3.B.

## 9. Evidencia de cierre y compuertas

| Compuerta | Resultado |
|---|---|
| `uv run --no-sync ruff check .` | ✅ `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ `128 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ `Success: no issues found in 63 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ `344 passed, 6 warnings`, cobertura **85.92% >= 80%** |
| `just gate` | ✅ `Gate estructural completo en verde.` |
| `maas sync .ai-wiki` / `maas check` | ✅ 13 nodos sincronizados; 0 colgantes y 0 aislados (ciclos intencionales) |

Pruebas P3.A: `tests/unit/domain/test_hierarchical_persistence.py` (identidad por contenido, madurez, cuadratura, supersesión por intento, plan de reanudación, integridad y serialización), `tests/unit/infrastructure/test_ingestion_manifest.py` (atomicidad, idempotencia, cola parcial de caída, corrupción interior, aislamiento por tenant, Zero-Log) y `tests/unit/application/test_ingest_manual_p3a.py` (fallo acotado de sub-lote, corte simulado y reanudación sin re-enriquecer lo comprometido, cuarentena de ventana aislada, idempotencia de corrida completa, no reutilización entre tenants y aborto que deja el manifiesto abierto). Dobles deterministas, sin Qdrant ni LM Studio reales.

## 10. Hallazgos y decisiones de implementación

- La deduplicación por `exists_by_file_hash` podía omitir archivos con persistencia parcial; cuando el manifiesto tiene ventanas no comprometidas se omite ese atajo y la reanudación filtra por unidad. Los hashes de archivo ya no se registran en logs de omisión.
- Un sub-lote fallido se registra con madurez pendiente (no persistida) y se reintenta con un registro posterior que lo supersede; la ventana queda `partial` sin abortar el documento.
- Una ventana en cuarentena no invalida la ejecución completa: se reprocesa con intento nuevo; solo la corrupción de cabecera aísla la ejecución. El aborto por LLM deja el manifiesto abierto para reanudar (sin estado terminal prematuro).
- La persistencia parcial de un upsert interno de Qdrant sigue siendo posible si el adaptador falla a mitad; el reintento es idempotente por `chunk_id`.
