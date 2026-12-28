# Spec anchor: [[spec-local-environment]] · [[spec-legacy-baseline]]
# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §4/§11/§13 (Adenda D v2)
# src/infrastructure/config/settings.py
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.domain.models.router_diagnostics import CONTRAST_MODES


class Settings(BaseSettings):
    """Strongly-typed, centralized application settings.

    Values are loaded from environment variables and/or a local ``.env`` file.
    No other module in the codebase should read environment variables directly.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM (LM Studio) ---
    llm_endpoint: str = Field(default="http://127.0.0.1:1234/v1")
    llm_model_chat: str = Field(default="qwen3-14b")
    llm_model_vision: str = Field(default="qwen2.5-vl-7b-instruct")
    # Legacy global text budget. It stays effective for generation unless the
    # dedicated budget below is explicitly configured (see the accessor).
    llm_timeout_seconds: int = Field(default=300, ge=1)
    llm_context_max_chars_per_chunk: int = Field(default=900, ge=100, le=8000)
    # Model lifecycle / 32GB RAM budget (SAD-02 §2.7, SAD-03 §10.1)
    llm_heavy_model_mutual_exclusion: bool = Field(default=True)
    llm_model_unload_on_role_switch: bool = Field(default=True)
    ingest_peak_memory_budget_mb: int = Field(default=512, ge=128, le=32768)
    # Opt-in VLM enrichment during ingestion. When disabled (default) the
    # use case stays deterministic and no vision model role is activated.
    ingest_vlm_enrichment_enabled: bool = Field(default=False)
    # P3.B: persist base chunks immediately and defer visual transcription to
    # the reentrant visual lane. Opt-in keeps the inline path as the default.
    ingest_deferred_visual_enrichment_enabled: bool = Field(default=False)
    ingest_deferred_visual_batch_size: int = Field(default=8, ge=1, le=64)
    ingest_contention_diagnostics_enabled: bool = Field(default=True)

    # --- Router governance (SAD-17 §4/§11: env-configurable under governed bounds) ---
    # The 32-48 token window bounds the JSON classification envelope; timeouts
    # and circuit-breaker contention are loaded from .env within validated caps.
    llm_router_max_tokens: int = Field(default=48, ge=32, le=48)
    llm_router_connect_timeout_seconds: float = Field(default=1.5, gt=0, le=30.0)
    llm_router_read_timeout_seconds: float = Field(default=10.0, gt=0, le=60.0)
    llm_router_failure_threshold: int = Field(default=3, ge=1, le=20)
    llm_router_recovery_seconds: float = Field(default=60.0, ge=1, le=600.0)

    # --- Inference budgets and concurrency ---
    llm_generation_connect_timeout_seconds: float = Field(default=3.0, gt=0)
    llm_generation_read_timeout_seconds: float = Field(default=120.0, gt=0)
    llm_vision_connect_timeout_seconds: float = Field(default=3.0, gt=0)
    llm_vision_read_timeout_seconds: float = Field(default=120.0, gt=0)
    llm_max_concurrency: int = Field(default=1, ge=1, le=16)
    # Must be >= vision read timeout to avoid queue-starvation degrading
    # enrichment under serialized 32 GB model switching.
    llm_queue_timeout_seconds: float = Field(default=120.0, gt=0)
    llm_health_cache_seconds: float = Field(default=30.0, ge=0)

    # --- Multimodal payload budget ---
    vision_max_images_per_turn: int = Field(default=3, ge=1, le=8)
    vision_max_long_edge_px: int = Field(default=1600, ge=256, le=4096)
    vision_jpeg_quality: int = Field(default=80, ge=50, le=95)
    vision_max_bytes_per_image: int = Field(default=1_500_000, ge=50_000)
    vision_max_total_payload_bytes: int = Field(default=4_000_000, ge=100_000)
    vision_thumbnail_long_edge_px: int = Field(default=512, ge=64, le=1024)
    vision_token_divisor: int = Field(default=28, ge=1)
    # Visual evidence returned to the UI is filtered by semantic similarity
    # against the operator query. The candidate pool is wider than the text
    # context so visual chunks ranked below the top-k can still be considered.
    vision_evidence_min_similarity: float = Field(default=0.55, ge=0.0, le=1.0)
    vision_evidence_candidate_limit: int = Field(default=24, ge=4, le=100)

    # --- FILES PRECESSED PATHS ---
    data_files_path: str = Field(default="./data")
    extracted_images_path: str = Field(default="extracted_images")
    processed_files_path: str = Field(default="processed_files")
    raw_files_path: str = Field(default="raw")

    @property
    def data_root(self) -> Path:
        """Root directory for every local artifact (originals and derived assets)."""
        return Path(self.data_files_path)

    @property
    def raw_files_dir(self) -> Path:
        """Directory holding the original source documents."""
        return self.data_root / self.raw_files_path

    @property
    def extracted_images_dir(self) -> Path:
        """Directory holding visual assets extracted from the source documents."""
        return self.data_root / self.extracted_images_path

    # --- Vector store (Qdrant) ---
    qdrant_url: str = Field(default="http://localhost:6333")
    qdrant_default_local_path: str = Field(default="./.qdrant_data")
    qdrant_collection_name: str = Field(default="technical_docs")
    qdrant_timeout_seconds: float = Field(default=2.0, ge=0.1)

    # --- Embeddings ---
    embedding_model_name: str = Field(default="BAAI/bge-m3")
    embedding_vector_dim: int = Field(default=1024, ge=1)
    embedding_batch_size: int = Field(default=32, ge=1, le=1024)
    hf_model_cache: str = Field(default="./.cache/models")

    # --- Ingestion ---
    ingestion_normal_page_limit: int = Field(default=50, ge=1)
    ingestion_batch_size_extended: int = Field(default=10, ge=1)
    ingestion_max_retries: int = Field(default=3, ge=0)
    ingest_max_workers: int = Field(default=4, ge=1, le=32)
    # Atomic persistence boundary inside a window (P3.A). Bounded to keep one
    # durable record small; tests lower it to exercise resumption.
    ingestion_sub_batch_size: int = Field(default=250, ge=1, le=1000)

    # --- Speech-to-Text ---
    stt_model_size: str = Field(default="base")
    stt_device: str = Field(default="cpu")

    # --- Application / Presentation ---
    log_level: str = Field(default="INFO")
    gradio_host: str = Field(default="127.0.0.1")
    gradio_port: int = Field(default=7860, ge=1, le=65535)
    # --- Visual enrichment cache (auxiliary, tenant-isolated) ---
    tenant_id: str = Field(default="default", min_length=1)
    visual_enrichment_cache_enabled: bool = Field(default=True)
    visual_enrichment_cache_dir: str = Field(default="data/cache/visual_enrichment")
    # --- Adaptive VLM cooldown (Fase 2 P1/P2, tenant-partitioned, bounded) ---
    ingest_adaptive_cooldown_enabled: bool = Field(default=True)
    ingest_adaptive_cooldown_window: int = Field(default=5, ge=2, le=50)
    ingest_adaptive_cooldown_ratio: float = Field(default=1.10, gt=1.0, le=10.0)
    ingest_adaptive_cooldown_min_increase_ms: float = Field(default=3000.0, ge=0.0)
    ingest_adaptive_cooldown_base_ms: float = Field(default=8000.0, ge=0.0, le=60000.0)
    ingest_adaptive_cooldown_max_ms: float = Field(default=20000.0, ge=0.0, le=60000.0)
    ingest_adaptive_cooldown_budget_ms: float = Field(default=60000.0, ge=0.0)
    # Explicit, auditable policy override and bounded local diagnostics (P2).
    ingest_vlm_force_reingest: bool = Field(default=False)
    ingest_diagnostics_enabled: bool = Field(default=False)
    ingest_artifact_cleanup_enabled: bool = Field(default=True)
    # --- Router contrast mode (SAD-17 §13, closed taxonomy) ---
    router_contrast_mode: str = Field(default="none")
    router_contrast_configuration_code: str = Field(default="none")

    @model_validator(mode="after")
    def _validate_adaptive_cooldown_budgets(self) -> "Settings":
        """Align cooldown waits with queue/vision timeouts (SAD-03 §10.11/§10.12)."""
        if self.llm_queue_timeout_seconds < self.llm_vision_read_timeout_seconds:
            raise ValueError("queue timeout must be >= vision read timeout")
        if self.ingest_adaptive_cooldown_base_ms > self.ingest_adaptive_cooldown_max_ms:
            raise ValueError("base cooldown must not exceed max cooldown")
        if self.ingest_adaptive_cooldown_max_ms / 1000.0 > self.llm_queue_timeout_seconds:
            raise ValueError("max cooldown must fit within queue timeout")
        if self.ingest_adaptive_cooldown_budget_ms < self.ingest_adaptive_cooldown_max_ms:
            raise ValueError("cooldown budget must cover at least one max wait")
        if self.router_contrast_mode not in CONTRAST_MODES:
            raise ValueError("unknown router contrast mode")
        self._validate_router_budget_hierarchy()
        return self

    def _validate_router_budget_hierarchy(self) -> None:
        """Enforce INV-B4: governed router timeouts stay below turn budgets."""
        if self.llm_router_connect_timeout_seconds >= self.llm_router_read_timeout_seconds:
            raise ValueError("router connect timeout must be < router read timeout")
        if self.llm_router_read_timeout_seconds >= self.effective_generation_read_timeout_seconds:
            raise ValueError("router read timeout must be < generation read timeout")
        if self.llm_router_read_timeout_seconds >= self.llm_vision_read_timeout_seconds:
            raise ValueError("router read timeout must be < vision read timeout")
        if self.llm_router_read_timeout_seconds > self.llm_queue_timeout_seconds:
            raise ValueError("router read timeout must fit within queue timeout")

    @property
    def effective_generation_read_timeout_seconds(self) -> float:
        """Resolve the text-generation read budget without conflating roles.

        An explicitly configured dedicated budget wins; otherwise the legacy
        global text budget stays effective for backwards compatibility (the
        validated local ``.env`` sets it to 300 s). Vision reads and queue
        waits keep their own fields.
        """
        if "llm_generation_read_timeout_seconds" in self.model_fields_set:
            return self.llm_generation_read_timeout_seconds
        return float(self.llm_timeout_seconds)

    @property
    def effective_router_timeout_seconds(self) -> tuple[float, float]:
        """Validated (connect, read) timeout pair injected into the LLM adapter."""
        return (
            self.llm_router_connect_timeout_seconds,
            self.llm_router_read_timeout_seconds,
        )
