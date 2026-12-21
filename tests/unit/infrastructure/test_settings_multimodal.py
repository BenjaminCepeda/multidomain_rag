"""Unit tests for multimodal/resource-budget settings (SAD-02 §2.7, SAD-03 §10.1)."""

from src.infrastructure.config.settings import Settings


def test_multimodal_model_role_defaults_preserve_single_endpoint() -> None:
    settings = Settings(_env_file=None)

    assert settings.llm_model_chat == "qwen3-14b"
    assert settings.llm_model_vision == "qwen2.5-vl-7b-instruct"
    assert settings.llm_heavy_model_mutual_exclusion is True
    assert settings.llm_model_unload_on_role_switch is True
    assert settings.ingest_peak_memory_budget_mb == 512


def test_multimodal_model_role_settings_are_configurable() -> None:
    settings = Settings(
        _env_file=None,
        llm_model_chat="text-model",
        llm_model_vision="vision-model",
        llm_heavy_model_mutual_exclusion=False,
        llm_model_unload_on_role_switch=False,
        ingest_peak_memory_budget_mb=384,
    )

    assert settings.llm_model_chat == "text-model"
    assert settings.llm_model_vision == "vision-model"
    assert settings.llm_heavy_model_mutual_exclusion is False
    assert settings.llm_model_unload_on_role_switch is False
    assert settings.ingest_peak_memory_budget_mb == 384


def test_vlm_ingestion_enrichment_is_explicitly_disabled_by_default() -> None:
    settings = Settings(_env_file=None)

    assert settings.ingest_vlm_enrichment_enabled is False


def test_vlm_ingestion_enrichment_is_configurable() -> None:
    settings = Settings(_env_file=None, ingest_vlm_enrichment_enabled=True)

    assert settings.ingest_vlm_enrichment_enabled is True


def test_visual_enrichment_policy_version_is_stable() -> None:
    from src.domain.services.visual_enrichment import VLM_ENRICHMENT_POLICY_VERSION

    assert VLM_ENRICHMENT_POLICY_VERSION == "1.1.0"


def test_queue_timeout_is_coherent_with_vision_read_timeout() -> None:
    settings = Settings(_env_file=None)

    assert settings.llm_queue_timeout_seconds >= settings.llm_vision_read_timeout_seconds
