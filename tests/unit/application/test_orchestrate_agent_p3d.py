"""TDD: P3.D template filtering in the visual evidence gallery."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.dtos.agent_dtos import InboundPayloadDTO
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.ids import ChunkId
from src.infrastructure.config.settings import Settings

from .test_orchestrate_agent import StubLLM, _use_case


def _tuned_settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        extracted_images_path="extracted_images",
        tenant_id="tenant-a",
        vision_template_page_ratio=0.1,
        vision_template_min_distinct_pages=2,
    )
    base.update(overrides)
    return Settings(**base)


def _asset_chunk(
    settings: Settings,
    name: str,
    *,
    page: int,
    digest: str,
    document_pages: int = 10,
    width: int = 200,
    height: int = 120,
    kind: str = "figure",
    treatment: str = "vlm_deep_analysis",
    page_height: float = 0.0,
    top: float = 0.0,
    bottom: float = 0.0,
    tenant: str | None = None,
    document: str = "doc-1",
) -> ManualChunk:
    images_dir = settings.extracted_images_dir
    images_dir.mkdir(parents=True, exist_ok=True)
    path = images_dir / name
    if not path.exists():
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + name.encode())
    metadata: dict[str, str | int | float | bool] = {
        "image_path": str(path),
        "image_sha256": digest,
        "visual_kind": kind,
        "visual_treatment": treatment,
        "document_page_count": document_pages,
        "vision_width": width,
        "vision_height": height,
        "page_height": page_height,
        "image_top": top,
        "image_bottom": bottom,
        "document_title": "Manual",
        "image_title": "Figura",
        "document_id": document,
        "source": f"{document}.pdf",
    }
    if tenant is not None:
        metadata["tenant_id"] = tenant
    return ManualChunk(
        chunk_id=ChunkId(f"{document}:{page}:{name}"),
        content="[IMAGEN] figura",
        page=page,
        is_visual=True,
        metadata=metadata,
    )


def _evidence(use_case, chunks, query: str):
    return use_case._collect_visual_evidence(EmbeddingVector(values=(0.1, 0.2)), chunks, query)


def _summary(caplog: pytest.LogCaptureFixture) -> str:
    return next(
        record.getMessage()
        for record in reversed(caplog.records)
        if record.getMessage().startswith("VISUAL_EVIDENCE | candidates=")
    )


def test_template_logo_is_excluded_and_technical_diagram_preserved(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _tuned_settings(tmp_path)
    chunks = [
        _asset_chunk(settings, "logo.png", page=1, digest="logo", width=48, height=48),
        _asset_chunk(settings, "logo.png", page=2, digest="logo", width=48, height=48),
        _asset_chunk(settings, "diagram.png", page=3, digest="diagram", width=900, height=600),
    ]
    use_case = _use_case(settings, chunks)

    with caplog.at_level(logging.INFO):
        evidence = _evidence(use_case, chunks, "explica el proceso")

    assert len(evidence) == 1
    assert evidence[0].page == 3
    summary = _summary(caplog)
    assert "template_groups=1" in summary
    assert "discarded_template=2" in summary
    assert "selected=1" in summary


def test_reused_technical_diagram_is_not_treated_as_template(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _tuned_settings(tmp_path, vision_template_page_ratio=0.5)
    chunks = [
        _asset_chunk(settings, "diagram.png", page=page, digest="diagram", width=900, height=600)
        for page in range(1, 6)
    ]
    use_case = _use_case(settings, chunks)

    with caplog.at_level(logging.INFO):
        evidence = _evidence(use_case, chunks, "explica el proceso")

    assert len(evidence) == 1
    summary = _summary(caplog)
    assert "template_groups=0" in summary
    assert "discarded_deduplicated=4" in summary


def test_identity_query_exception_keeps_logo(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _tuned_settings(tmp_path, vision_template_page_ratio=0.25)
    chunks = [
        _asset_chunk(settings, "logo.png", page=page, digest="logo", width=48, height=48)
        for page in range(1, 4)
    ]
    use_case = _use_case(settings, chunks)

    with caplog.at_level(logging.INFO):
        evidence = _evidence(use_case, chunks, "muéstrame el logo de la universidad")

    assert len(evidence) == 1
    summary = _summary(caplog)
    assert "intent_exception=True" in summary
    assert "template_groups=0" in summary


def test_foreign_tenant_assets_are_discarded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _tuned_settings(tmp_path)
    chunks = [_asset_chunk(settings, "foreign.png", page=1, digest="foreign", tenant="tenant-b")]
    use_case = _use_case(settings, chunks)

    with caplog.at_level(logging.INFO):
        evidence = _evidence(use_case, chunks, "explica el proceso")

    assert evidence == ()
    assert "discarded_tenant=1" in _summary(caplog)


def test_unknown_page_count_degrades_to_no_exclusion(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _tuned_settings(tmp_path)
    chunks = [
        _asset_chunk(
            settings,
            "logo.png",
            page=page,
            digest="logo",
            document_pages=0,
            width=48,
            height=48,
        )
        for page in range(1, 4)
    ]
    use_case = _use_case(settings, chunks)

    with caplog.at_level(logging.INFO):
        evidence = _evidence(use_case, chunks, "explica el proceso")

    assert len(evidence) == 1
    assert "pages_unknown=1" in _summary(caplog)


def test_text_only_qa_policy_survives_template_filtering(tmp_path: Path) -> None:
    settings = _tuned_settings(tmp_path)
    chunks = [
        _asset_chunk(settings, "logo.png", page=page, digest="logo", width=48, height=48)
        for page in range(1, 4)
    ]
    llm = StubLLM()
    use_case = _use_case(settings, chunks, llm=llm)

    result = use_case.execute(InboundPayloadDTO(user_input="explica el proceso"))

    assert result.used_tool == "buscar_manual"
    assert result.visual_evidence == ()
    assert llm.last_attach_images is False
    assert llm.analyzed_images == []
