# Motor RAG Multidominio (`multidomain_rag`)

Motor de Generación Aumentada por Recuperación (RAG) **local-first** y agnóstico al dominio: ingesta documentos técnicos PDF, indexa texto y figuras en Qdrant y responde preguntas con un LLM local, con citas trazables, evidencia visual y telemetría sin contenido sensible.

> Línea base documental: rama `docs/legacy-architecture-baseline`. Esta iteración **no cambia comportamiento**: solo levanta la arquitectura real, los contratos, los flujos, las pruebas y la deuda técnica en `.ai-wiki/`.

---

## 1. Propósito y capacidades actuales

- **Ingesta** de PDFs con deduplicación por SHA-256, extracción de párrafos y figuras, derivados visuales y micro-lotes de 250 fragmentos.
- **Indexación híbrida** en Qdrant: vector denso `BAAI/bge-m3` (1024 dims, coseno) + sparse BM25 (`Qdrant/bm25`), fusionados por RRF, con ids de punto deterministas.
- **Recuperación y orquestación** con tres herramientas (`buscar_manual`, `analizar_imagen`, `responder_directo`), enrutador LLM con fail-open y circuit breaker, y detector determinista de intención visual.
- **Respuestas con citas** reparadas cuando el modelo local copia etiquetas genéricas o trunca el corchete final.
- **Evidencia visual** re-puntuada por similitud coseno, con miniatura para el chat y original bajo demanda.
- **Voz** parcial: transcripción local con Faster-Whisper que rellena el cuadro de texto (sin TTS y sin envío de audio al orquestador).
- **Gestión de fuentes**: listado, borrado y purga en cascada de vectores y artefactos físicos.
- **UI Gradio** en `127.0.0.1:7860` con pestañas *Estado*, *Ingesta* y *Operación*.

---

## 2. Arquitectura general (Hexagonal / Ports & Adapters)

```text
main.py ──> CompositionRoot.build() ──> ApplicationContext ──> Gradio (presentation)
                                                                  │
                                                                  ▼
                                     application/use_cases + application/dtos
                                                                  │
                                                                  ▼
                                     domain/ (models, ports, services, exceptions)
                                                                  ▲
                                                                  │ implementa
                      infrastructure/ (adapters, config, composition, hardware)
```

| Capa | Responsabilidad | Directorio |
|---|---|---|
| Dominio | Objetos de valor inmutables, puertos (ABC), servicios deterministas y errores tipados. Sin frameworks. | `src/domain/` |
| Aplicación | Casos de uso `IngestManual`, `OrchestrateAgent` y `ManageSources`; DTOs de entrada/salida. | `src/application/` |
| Infraestructura | Adaptadores Qdrant, PyMuPDF, sentence-transformers, LM Studio HTTP y Faster-Whisper; `Settings` y `CompositionRoot`. | `src/infrastructure/` |
| Presentación | UI Gradio, presentador de estado y estilos. Delgada, sin lógica de negocio. | `src/presentation/` |

El único punto de construcción del grafo de objetos es `src/infrastructure/composition/root.py`; `main.py` inicia la aplicación desde ahí. Los puertos y esquemas están registrados en `.ai-wiki/spec-contracts-schemas.md`.

---

## 3. Entorno y estación local

| Requisito | Detalle |
|---|---|
| Python | 3.13.x (`>=3.13,<3.14`) |
| Gestor de dependencias | `uv` + `uv.lock` (índice CPU explícito para PyTorch). Sin `pip` global. |
| LM Studio | Servidor OpenAI-compatible en `/v1` (por defecto `http://127.0.0.1:1234/v1`) con modelo chat/visión `qwen3-14b`. Alternativa documentada: Ollama. |
| Qdrant | URL configurable; si el remoto falla, usa automáticamente `.qdrant_data` en modo local. |
| Modelos | `BAAI/bge-m3` en `.cache/models` (caché local observada de varios GB); Faster-Whisper `base` en CPU/`int8`. |
| Audio | `pydub` invoca el binario `ffmpeg` del sistema para normalizar a 16 kHz mono. |
| Hardware | `DeviceFactory` prefiere DirectML/OpenVINO/CUDA/ROCM/Azure y cae a CPU. Concurrencia al LLM = 1 para no saturar la estación. |
| Configuración | `.env` local (git-ignorado) cargado por `pydantic-settings` en `src/infrastructure/config/settings.py`. Plantilla no sensible en `.env.example` (variables del enrutador y presupuestos gobernados documentados en `.ai-wiki/spec-phase4-b-qa-routing-resilience.md` §11). |

**Presupuestos vigentes:** enrutador configurable por `.env` (`LLM_ROUTER_*`, cotas gobernadas `INV-B4` en SAD-17 §11); 3 imágenes por turno (≤1.5 MB c/u, ≤4 MB de payload), 1600 px de arista larga, 900 chars por fragmento en el prompt, 24 candidatos visuales con similitud ≥0.55, 1 petición LLM concurrente con cola de 30 s.

**Plataforma:** desarrollado y verificado en Linux/WSL; el código contempla rutas Windows en varias utilidades.

---

## 4. Flujos de trabajo principales

### 4.1 Arrancar la aplicación

```bash
uv sync --frozen --all-extras
uv run --no-sync python main.py
```

La UI queda en `http://127.0.0.1:7860`. La pestaña *Estado* muestra disponibilidad de LM Studio, Qdrant y el modelo de embeddings.

### 4.2 Ingestar documentos

1. Pestaña **Ingesta** → seleccionar uno o más PDF.
2. Política: `auto` (por defecto), `normal` o `extended`. **Estado actual:** el selector existe en la UI pero el caso de uso aún no aplica políticas por número de páginas (deuda D-05).
3. *Ingestar documentos* ejecuta la ingesta en un hilo de fondo y muestra progreso, duplicados omitidos, fragmentos indexados y archivos fallidos.
4. *Refrescar fuentes* lista las fuentes indexadas; *Eliminar fuente* / *Eliminar todas* purgan vectores y artefactos físicos.

### 4.3 Consultar

- **Texto:** escribir la pregunta en *Operación* → *Send*. Se muestran la herramienta usada, tiempos por fase, degradación y citas.
- **Figuras de los manuales:** preguntar por un diagrama, esquema o arquitectura; el detector de intención visual fuerza el análisis de la evidencia indexada y muestra miniaturas en el chat.
- **Imagen propia:** botón `+` → *Subir Archivo* o *Abrir Camara*, luego *Send*.
- **Audio:** botón *Mic* → grabar; la transcripción aparece en el cuadro de texto y se envía como consulta textual.
- **Evidencia original:** el acordeón *Evidencia original (bajo demanda)* permite ver/previewar las imágenes completas.

### 4.4 Verificar calidad

```bash
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python -m mypy
uv run --no-sync python -m pytest
```

También disponible `just gate` (lint + tipado) y `just test`.

---

## 5. Estado actual del proyecto (línea base)

| Ítem | Estado |
|---|---|
| Compuertas `ruff`, `ruff format`, `mypy --strict` | ✅ En verde |
| Pruebas | ✅ 529/529 casos pasan (unitarias + integración/E2E D-10 + SAD-16/17/18 + Adenda D v2 + Adenda E) |
| Cobertura | ✅ **87.71%** frente a umbral **80%** (D-01 cerrada en `feat/test-coverage-80`) |
| Pruebas de integración | ✅ E2E D-10 con dobles deterministas (sin Qdrant/LM Studio reales) |
| CI | ❌ No hay workflows `.github/`; las compuertas se ejecutan localmente |
| Políticas de ingesta / checkpointing | ❌ Declaradas en la SAD objetivo y en `Settings`, pero no implementadas |
| TTS / audio al orquestador | ❌ No implementado |
| Wiki / grafo `maas` | ✅ 18 nodos sincronizados; 0 enlaces colgantes y 0 nodos aislados (los ciclos son consecuencia de los wikilinks bidireccionales) |
| Enriquecimiento VLM en ingesta | ⚙️ Opt-in con `INGEST_VLM_ENRICHMENT_ENABLED=true` (default `False`); usa modelo de visión configurado y exclusión mutua 32 GB. Cambiar el flag, el modelo o la versión de política (`1.1.0`) exige reingestar las fuentes |
| Estado de servicio / preflight VLM | ✅ UI muestra disponibilidad independiente de roles texto/visión (consulta pasiva). Con VLM habilitado, la ingesta se bloquea fail-fast si falta un rol o falla la verificación previa |
| Caché determinista de enriquecimiento visual | ✅ Reutilización por tenant + hash de activo derivado + versión de política/transformación; solo representaciones no degradadas; fallos de caché degradan a miss sin interrumpir la ingesta |
| Estabilización P0 (corte temprano y ahorro auditable) | ✅ Racha de indisponibilidad global por lote/tenant actualizada solo por inferencia efectiva (reutilización neutral); resumen único `completed|aborted` con `reused`/`inferred`/`degraded` y `reuse_saved_ms`; aborto sin persistencia parcial |
| Contención adaptativa P1 (Fase 2) | ✅ `INGEST_ADAPTIVE_COOLDOWN_*` (enabled, window, ratio, min_increase_ms, base_ms, max_ms, budget_ms): espera acotada calculada del incremento sobre el promedio móvil de inferencias efectivas por tenant antes de encadenar fallos; no sustituye el aborto global por indisponibilidad sostenida; cuadratura `accounting=square|mismatch` y ventanas acotadas/reanudables alineadas con `INGESTION_BATCH_SIZE_EXTENDED` |
| Resiliencia, identidad y ventanas P2 (Fase 2) | ✅ Recalibración a 33–45 s (`INGEST_ADAPTIVE_COOLDOWN_RATIO=1.10`, `MIN_INCREASE_MS=3000`, `BASE_MS=8000`, `MAX_MS=20000`, `BUDGET_MS=60000`) con `baseline=insufficient|ready` y `abrupt_engine_drop`; admisión por identidad canónica con envío único y colapso de duplicados antes de inferir; `INGEST_VLM_FORCE_REINGEST` (anulación auditada), `INGEST_DIAGNOSTICS_ENABLED` (opt-in, sin rutas ni secretos) e `INGEST_ARTIFACT_CLEANUP_ENABLED` (higiene de derivados huérfanos); checkpoints atómicos por ventana con cuarentena de degradados |

| Adenda SAD-17 (Entrega C: enrutador configurable) | ✅ `LLM_ROUTER_*`, `LLM_GENERATION_*`, `LLM_VISION_*` y `LLM_QUEUE_TIMEOUT_SECONDS` cargados desde `.env` bajo cotas gobernadas y validadas (`INV-B4`, sin bloqueo rígido `[8, 10]`); inyección en `LocalLLMAdapter` vía `CompositionRoot`; separación intacta entre `router_timeout`, fallo de recuperación y `evidence_absent`; plantilla `.env.example` sin secretos |
| Estabilización Entrega B (SAD-16/17/18) | ✅ Cierre de ingesta ligado a compromiso durable (`committed|partial|quarantined|aborted`) con purga solo en `committed` y eventos `source=opaque`; consultas `meta`/`availability`/`capabilities` exentas de recuperación con `evidence_state` y causas de enrutador diferenciadas de `evidence_absent`; verificación pasiva de residencia/presupuesto visual (`GET /models`, sin `POST` ni role switch síncrono) con degradación no destructiva `defer`/`controlled_reject`/`traceable_degradation`. Presupuestos y concurrencia efectiva 1 intactos |

| Adenda D v2 (SAD-16/17: proyección de catálogo y evidencia de enrutador) | ✅ Resultado de ingesta muestra `Estado terminal`, `Catalogo: cargado|no cargado`, `Exito: si|no`, `Motivo`, `Retencion`, `Cuadratura`, `Sub-lotes comprometidos`, `Cobertura visual`, `Items visuales degradados` y `Items visuales diferidos`; el catálogo depende del compromiso BASE durable, no de la completitud visual. Turnos de enrutador degradados o en contraste explícito (`ROUTER_CONTRAST_MODE=baseline|changed`, `ROUTER_CONTRAST_CONFIGURATION_CODE`) emiten `ROUTER_EVIDENCE` Zero-Log y persisten JSONL por tenant en `data/router_evidence/`; los turnos sanos sin contraste no escriben registro durable. `QDRANT_STORAGE` y el resto de trazas omiten rutas/URLs |
| Adenda E (SAD-16/18: purga e invalidación) | ✅ «Eliminar todas las fuentes ingestadas» purga vectores, originales, imágenes extraídas, manifiestos/checkpoints y diagnósticos del inquilino, e invalida caché visual, referencias de latencia, contención, breaker de enrutador, caché de salud y rol activo sin reiniciar el proceso (`PURGE_INVALIDATION` Zero-Log, fallos aislados por componente). El borrado manual de registros de corrida se detecta sin reinicio; el rechazo pasivo de rol visual sigue siendo trazable y no fuerza inferencia |

La decisión registrada en la línea base inicial fue **documentar la brecha de cobertura sin tocar código, pruebas ni umbrales** (D-01 cerrada posteriormente).

---

## 6. Documentación y gobernanza

- `.ai-wiki/00-spec-matrix.md`: matriz SAD de todos los nodos y su trazabilidad con el código.
- `.ai-wiki/spec-legacy-baseline.md`: arquitectura y capacidades reales (fuente de verdad del estado actual).
- `.ai-wiki/spec-architecture-target.md`: SAD objetivo v1.0.0 (histórica; sus secciones 8–9 están desactualizadas).
- `.ai-wiki/spec-contracts-schemas.md`, `spec-multimodal-flows.md`, `spec-testing-quality.md`, `spec-technical-debt.md`, `spec-local-environment.md`, `spec-adr-observed.md`.
- `AGENTS.md`: gobernanza operativa (SAD, TDD, Gitflow estricto, `uv`, `maas`).
- `MEMORY.md`: memoria transaccional con hallazgos, decisiones y pendientes.

Sincronizar la memoria após editar la wiki:

```bash
maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag sync .ai-wiki
maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag check
```

**Gitflow:** trabajar siempre en ramas creadas desde `develop` (`docs/`, `feat/`, `fix/`, `chore/`), con Conventional Commits; el Arquitecto crea y fusiona el PR.
