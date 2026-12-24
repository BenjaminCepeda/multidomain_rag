# SAD-07 · Entorno y estación local

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-legacy-baseline]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-testing-quality]], [[.ai-wiki/spec-technical-debt]].

## 1. Toolchain

| Elemento | Valor observado |
|---|---|
| Sistema | Linux (WSL en la estación del Arquitecto; el código contempla rutas Windows en `PurePosixPath`/`os.path`) |
| Python | 3.13.16 (`requires-python >=3.13,<3.14`) |
| Gestor | `uv` exclusivo; `uv.lock` versionado; siguiente índice explícito `pytorch-cpu` para `torch==2.6.0` |
| Entorno | `.venv/` ignorado; compuertas ejecutadas con `uv run --no-sync` |
| Calidad | `ruff>=0.6`, `mypy>=1.11` estricto, `pytest>=8` + `pytest-cov>=5` (resuelto 9.1.1 / 7.1.0) |
| Orquestador | `justfile` (`sync`, `gate`, `lint`, `typecheck`, `test`) |

Dependencias principales: `gradio==5.29.0`, `requests==2.32.3`, `audioop-lts==0.2.1`, `pydantic>=2.9`, `pydantic-settings>=2.6`, `sentence-transformers>=3.3`, `torch==2.6.0` CPU, `pymupdf==1.25.1`, `qdrant-client==1.12.0`, `pillow>=11,<12`, `faster-whisper>=1.0`, `pydub==0.25.1`.

## 2. Servicios locales

| Servicio | Configuración por defecto | Observación |
|---|---|---|
| LM Studio | `LLM_ENDPOINT` en `.env` (OpenAI-compatible, `/v1`); `LLM_MODEL_CHAT=qwen3-14b`, `LLM_MODEL_VISION=qwen2.5-vl-7b-instruct` (defaults en código alineados al smoke 2026-12-21) | El proveedor alternativo documentado en `.env` es Ollama, con endpoints/modelos comentados |
| Qdrant | `QDRANT_URL` en `.env`; fallback automático a `QDRANT_DEFAULT_LOCAL_PATH=./.qdrant_data` si falla el remoto | Colección `technical_docs`; `qdrant_timeout_seconds=2.0` |
| Embeddings | `BAAI/bge-m3`, 1024 dims, `HF_MODEL_CACHE=./.cache/models` | Caché local observada de ~4.3 GB: no cargar modelos duplicados |
| STT | Faster-Whisper `base`, `device=cpu`, `compute_type=int8` | Requiere PyAV; `pydub` invoca `ffmpeg` del sistema |
| UI | Gradio `127.0.0.1:7860`, `share=False`, `allowed_paths=[data_root]` | Sin exposición pública |

## 3. Variables de entorno (solo nombres; valores redactados)

`LLM_ENDPOINT`, `LLM_MODEL_CHAT`, `LLM_MODEL_VISION`, `LLM_TIMEOUT_SECONDS`, `LLM_ROUTER_CONNECT_TIMEOUT_SECONDS`, `LLM_ROUTER_READ_TIMEOUT_SECONDS`, `LLM_ROUTER_MAX_TOKENS`, `LLM_ROUTER_FAILURE_THRESHOLD`, `LLM_ROUTER_RECOVERY_SECONDS`, `LLM_GENERATION_CONNECT_TIMEOUT_SECONDS`, `LLM_GENERATION_READ_TIMEOUT_SECONDS`, `LLM_VISION_CONNECT_TIMEOUT_SECONDS`, `LLM_VISION_READ_TIMEOUT_SECONDS`, `LLM_QUEUE_TIMEOUT_SECONDS`, `DATA_FILES_PATH`, `EXTRACTED_IMAGES_PATH`, `PROCESSED_FILES_PATH`, `RAW_FILES_PATH`, `QDRANT_URL`, `QDRANT_DEFAULT_LOCAL_PATH`, `QDRANT_COLLECTION_NAME`, `EMBEDDING_MODEL_NAME`, `EMBEDDING_VECTOR_DIM`, `HF_MODEL_CACHE`, `INGEST_MAX_WORKERS`, `INGEST_VLM_ENRICHMENT_ENABLED` (control explícito de enriquecimiento VLM en ingesta; default `False`). El archivo `.env` está git-ignorado; `.env.example` versiona una plantilla sin secretos ni valores sensibles (SAD-17 §11).

Coherencia de timeouts/concurrencia (v1.0.0, actualizada en P2.1 y Adenda C SAD-17 §11): los presupuestos y tiempos de lectura/contención del enrutador son configurables por `.env` bajo cotas gobernadas y validadas (`INV-B4`: connect `(0, 30]`, read `(0, 60]`, `connect < read < min(generación, visión)`, `read <= cola`, `failure_threshold ∈ [1, 20]`, `recovery_seconds ∈ [1, 600]`), sustituyendo el bloqueo rígido previo `[8, 10] s`; los valores vigentes de `.env` conservan la jerarquía operativa (`1.5/10.0 s` enrutador, `300 s` texto efectivo, `120 s` visión/cola, `3` fallos / `60 s` recuperación). `llm_max_concurrency=1`, exclusión mutua chat/visión activa, `llm_queue_timeout_seconds` por defecto 120 s (>= `llm_vision_read_timeout_seconds=120 s`) para evitar degradaciones por cola cuando la visión consume su presupuesto completo; la lectura de texto/generación conserva el presupuesto global legado (`llm_timeout_seconds=300 s` en `.env`) salvo que `llm_generation_read_timeout_seconds` se configure explícitamente. La disponibilidad de roles se comprueba por `GET /models` pasivo (sin inferencia/cambio de rol). Coherencia Fase 2 (P1): `ingest_adaptive_cooldown_max_ms` (default 2 s) <= `llm_queue_timeout_seconds` (60 s) y presupuesto agregado `ingest_adaptive_cooldown_budget_ms` (default 10 s) por lote; las ventanas acotadas de archivos siguen `ingestion_batch_size_extended` (default 10). Recalibración P2 (escala real 33–45 s): `ingest_adaptive_cooldown_min_increase_ms=3000`, `_ratio=1.10`, `_base_ms=8000`, `_max_ms=20000` (20 s <= `llm_queue_timeout_seconds=120 s`), `_budget_ms=60000`; `ingest_vlm_force_reingest=False` (anulación explícita auditada), `ingest_diagnostics_enabled=False` (opt-in de desarrollo/pruebas), `ingest_artifact_cleanup_enabled=True` (higiene de derivados huérfanos bajo `extracted_images_dir`).

Excepciones a la centralización, documentadas en D-07: `ORT_INTRA_THREADS`, `ORT_INTER_THREADS` y `HF_MODEL_CACHE` leídos con `os.getenv` fuera de `Settings`.

## 4. Rutas de datos

| Ruta | Uso |
|---|---|
| `data/raw/` | Documentos originales (configurable vía `RAW_FILES_PATH`) |
| `data/extracted_images/` | Originales, derivados de visión y miniaturas |
| `data/processed_files/` | Espacio reservado por configuración |
| `.qdrant_data/` | Colección local de Qdrant (git-ignorada) |
| `.cache/models/` | Caché de Hugging Face / sentence-transformers |
| `src/presentation/assets/style.css` | Estilos de la UI |

`data/`, `.qdrant_data/`, `.cache/`, `.env` y `.coverage` están git-ignorados. No hay corpus semilla versionado (D-17).

## 5. Hardware y presupuestos locales

`DeviceFactory` consulta proveedores disponibles de `onnxruntime` en orden DirectML → OpenVINO → CUDA → ROCm → Azure → CPU y siempre termina en `CPUExecutionProvider`. Para sentence-transformers se usa `cpu` salvo CUDA explícito; el adaptador LLM solo registra el proveedor porque la inferencia ocurre por HTTP en LM Studio. La concurrencia al LLM está limitada a 1 solicitud con semáforo y cola de 30 s para no saturar la estación.

Presupuestos completos en [[.ai-wiki/spec-multimodal-flows]] §7. Regla operativa: no cargar simultáneamente modelos duplicados ni ejecutar compuertas pesadas en paralelo.

## 6. Comandos de verificación local

```bash
uv sync --frozen --all-extras
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python -m mypy
uv run --no-sync python -m pytest
uv run --no-sync python main.py
maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag sync .ai-wiki
maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag check
```

`uv run --no-sync python main.py` requiere LM Studio (o endpoint compatible) y la colección Qdrant accesible; si el remoto falla se usa `.qdrant_data`.

Referencia: [[.ai-wiki/spec-phase4-b-qa-routing-resilience]] §4/§11 y [[.ai-wiki/00-spec-matrix]].
