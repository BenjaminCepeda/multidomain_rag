import pytest
from pydantic import ValidationError

from src.infrastructure.config.settings import Settings


def test_settings_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.llm_model_chat == "qwen3-14b"
    assert s.embedding_vector_dim == 1024
    assert s.embedding_batch_size == 32
    assert s.llm_context_max_chars_per_chunk == 900
    assert s.gradio_port == 7860
    assert s.llm_router_max_tokens == 48
    assert 32 <= s.llm_router_max_tokens <= 48
    assert s.llm_router_connect_timeout_seconds == 1.5
    assert s.llm_router_read_timeout_seconds == 10.0
    assert 0 < s.llm_router_read_timeout_seconds <= 60.0
    assert s.llm_generation_read_timeout_seconds == 120.0
    assert s.llm_vision_read_timeout_seconds == 120.0
    assert s.llm_queue_timeout_seconds == 120.0
    assert s.llm_timeout_seconds == 300
    assert s.llm_max_concurrency == 1
    assert s.vision_max_images_per_turn == 3
    assert s.vision_max_long_edge_px == 1600
    assert s.vision_jpeg_quality == 80
    assert s.vision_max_total_payload_bytes == 4_000_000
    assert s.vision_thumbnail_long_edge_px == 512
    assert s.vision_evidence_min_similarity == 0.55
    assert s.vision_evidence_candidate_limit == 24


@pytest.mark.parametrize("value", [0.5, 5.0, 10.0, 30.0, 60.0])
def test_router_read_timeout_accepts_governed_bounds(value: float) -> None:
    """Adenda C: the rigid [8, 10] s lock is replaced by governed bounds."""
    s = Settings(
        _env_file=None,
        llm_router_connect_timeout_seconds=round(value / 2, 3),
        llm_router_read_timeout_seconds=value,
    )
    assert s.llm_router_read_timeout_seconds == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("llm_router_read_timeout_seconds", 0.0),
        ("llm_router_read_timeout_seconds", -1.0),
        ("llm_router_read_timeout_seconds", 60.1),
        ("llm_router_connect_timeout_seconds", 0.0),
        ("llm_router_connect_timeout_seconds", 30.1),
        ("llm_router_failure_threshold", 0),
        ("llm_router_failure_threshold", 21),
        ("llm_router_recovery_seconds", 0.0),
        ("llm_router_recovery_seconds", 600.1),
        ("llm_router_max_tokens", 31),
        ("llm_router_max_tokens", 49),
    ],
)
def test_router_settings_reject_values_outside_governed_bounds(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


@pytest.mark.parametrize(
    "overrides",
    [
        {"llm_router_connect_timeout_seconds": 2.0, "llm_router_read_timeout_seconds": 2.0},
        {"llm_router_connect_timeout_seconds": 3.0, "llm_router_read_timeout_seconds": 2.0},
        {"llm_router_read_timeout_seconds": 30.0, "llm_generation_read_timeout_seconds": 30.0},
        {"llm_router_read_timeout_seconds": 20.0, "llm_vision_read_timeout_seconds": 20.0},
        {"llm_router_read_timeout_seconds": 20.0, "llm_queue_timeout_seconds": 10.0},
    ],
)
def test_router_budget_hierarchy_rejects_incoherent_combinations(overrides: dict) -> None:
    """INV-B4: governed bounds must also satisfy the validated timeout hierarchy."""
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **overrides)


def test_router_budget_accepts_governed_higher_contention_profile() -> None:
    settings = Settings(
        _env_file=None,
        llm_router_connect_timeout_seconds=3.0,
        llm_router_read_timeout_seconds=30.0,
        llm_router_failure_threshold=5,
        llm_router_recovery_seconds=120.0,
        llm_generation_read_timeout_seconds=180.0,
        llm_vision_read_timeout_seconds=120.0,
        llm_queue_timeout_seconds=120.0,
    )
    assert settings.effective_router_timeout_seconds == (3.0, 30.0)
    assert settings.llm_router_failure_threshold == 5
    assert settings.llm_router_recovery_seconds == 120.0


def test_router_budget_is_loaded_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_ROUTER_CONNECT_TIMEOUT_SECONDS", "2.5")
    monkeypatch.setenv("LLM_ROUTER_READ_TIMEOUT_SECONDS", "25.0")
    monkeypatch.setenv("LLM_ROUTER_FAILURE_THRESHOLD", "4")
    monkeypatch.setenv("LLM_ROUTER_RECOVERY_SECONDS", "45.0")
    monkeypatch.setenv("LLM_ROUTER_MAX_TOKENS", "40")
    monkeypatch.setenv("LLM_GENERATION_READ_TIMEOUT_SECONDS", "300.0")
    monkeypatch.setenv("LLM_QUEUE_TIMEOUT_SECONDS", "120.0")

    settings = Settings(_env_file=None)

    assert settings.effective_router_timeout_seconds == (2.5, 25.0)
    assert settings.llm_router_failure_threshold == 4
    assert settings.llm_router_recovery_seconds == 45.0
    assert settings.llm_router_max_tokens == 40
    assert settings.effective_generation_read_timeout_seconds == 300.0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("vision_evidence_min_similarity", -0.1),
        ("vision_evidence_min_similarity", 1.1),
        ("vision_evidence_candidate_limit", 3),
        ("vision_evidence_candidate_limit", 101),
    ],
)
def test_visual_evidence_settings_reject_values_outside_the_contract(
    field: str, value: float
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


def test_settings_env_override(monkeypatch) -> None:
    monkeypatch.setenv("LLM_MODEL_CHAT", "test-model")
    monkeypatch.setenv("EMBEDDING_VECTOR_DIM", "512")
    s = Settings(_env_file=None)
    assert s.llm_model_chat == "test-model"
    assert s.embedding_vector_dim == 512


def test_operative_timeout_block_is_accepted() -> None:
    """The validated local block (vision 120 s, queue 120 s, text 300 s) is coherent."""
    settings = Settings(
        _env_file=None,
        llm_vision_connect_timeout_seconds=6.0,
        llm_vision_read_timeout_seconds=120.0,
        llm_queue_timeout_seconds=120.0,
        llm_timeout_seconds=300,
    )

    assert settings.llm_vision_read_timeout_seconds == 120.0
    assert settings.llm_queue_timeout_seconds == 120.0
    assert settings.llm_timeout_seconds == 300


def test_generation_read_timeout_falls_back_to_legacy_global() -> None:
    """Without an explicit dedicated budget, the legacy global remains effective."""
    settings = Settings(_env_file=None, llm_timeout_seconds=300)

    assert settings.effective_generation_read_timeout_seconds == 300.0


def test_generation_read_timeout_prefers_explicit_dedicated_budget() -> None:
    settings = Settings(
        _env_file=None,
        llm_generation_read_timeout_seconds=90.0,
        llm_timeout_seconds=300,
    )

    assert settings.effective_generation_read_timeout_seconds == 90.0


def test_queue_timeout_below_vision_read_timeout_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            llm_vision_read_timeout_seconds=120.0,
            llm_queue_timeout_seconds=30.0,
        )
